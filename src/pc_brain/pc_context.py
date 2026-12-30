"""Profiled PC context (quick/normal/deep), strict pause redaction, one-time consent, and KeyError-free deltas (R05, R07, R09)."""

from __future__ import annotations

import ctypes
import hashlib
import os
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import psutil

from .adapters import AdapterBundle, default_adapters
from .config import (
    APP_REGISTRY,
    ES_EXE,
    FD_EXE,
    JQ_EXE,
    RG_EXE,
    enable_dpi_awareness,
    is_protected_window_title,
)
from .gate import GateService, get_gate
from .memory_db import list_memories
from .models import ActionStatus, ErrorCode
from .overlay_bridge import request_user_consent, show_status_banner

_CACHE_MAX = 32
_CACHE: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()
_CACHE_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[Any, ...], threading.Event] = {}
_HEALTH_CACHE: tuple[float, dict[str, Any]] | None = None
_HEALTH_TTL_S = 10.0

_REV_LOCK = threading.Lock()
_REV_COUNTER = 0
_REV_HISTORY: OrderedDict[int, dict[str, Any]] = OrderedDict()
_REV_HISTORY_MAX = 24
_LAST_SIG_BY_PROFILE: dict[str, str] = {}
_CACHE_STATS = {"hits": 0, "misses": 0, "coalesced": 0}


def get_cache_stats() -> dict[str, int]:
    with _CACHE_LOCK:
        return dict(_CACHE_STATS)


def clear_sensitive_caches() -> None:
    global _HEALTH_CACHE
    with _CACHE_LOCK:
        _CACHE.clear()
        _HEALTH_CACHE = None
    with _REV_LOCK:
        _REV_HISTORY.clear()
        _LAST_SIG_BY_PROFILE.clear()


def _cache_get(key: tuple[Any, ...], now: float) -> Any | None:
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if not entry:
            return None
        exp, val = entry
        if now > exp:
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        _CACHE_STATS["hits"] += 1
        return val


def _cache_put(key: tuple[Any, ...], val: Any, ttl_s: float, now: float) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (now + ttl_s, val)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)


def _coalesce_call(key: tuple[Any, ...], ttl_s: float, fn) -> tuple[Any, bool]:
    hit = _cache_get(key, time.monotonic())
    if hit is not None:
        return hit, True
    is_leader = False
    with _CACHE_LOCK:
        ev = _INFLIGHT.get(key)
        if ev is None:
            ev = threading.Event()
            _INFLIGHT[key] = ev
            is_leader = True
            _CACHE_STATS["misses"] += 1
        else:
            _CACHE_STATS["coalesced"] += 1
    if not is_leader:
        ev.wait(timeout=3.0)
        hit = _cache_get(key, time.monotonic())
        if hit is not None:
            return hit, True
        return fn(), False
    try:
        val = fn()
        _cache_put(key, val, ttl_s, time.monotonic())
        return val, False
    finally:
        with _CACHE_LOCK:
            _INFLIGHT.pop(key, None)
        ev.set()


def _redact_title(title: str, max_len: int = 48) -> str:
    if not title:
        return ""
    if is_protected_window_title(title):
        return "[PROTECTED_WINDOW]"
    clean = " ".join(title.split())
    return clean[:max_len] + ("…" if len(clean) > max_len else "")


def _next_revision(profile: str, sig: str, state_summary: dict[str, Any]) -> tuple[int, bool]:
    global _REV_COUNTER
    with _REV_LOCK:
        prev_sig = _LAST_SIG_BY_PROFILE.get(profile)
        changed = sig != prev_sig
        if changed or _REV_COUNTER == 0:
            _REV_COUNTER += 1
            _LAST_SIG_BY_PROFILE[profile] = sig
            _REV_HISTORY[_REV_COUNTER] = {"profile": profile, "sig": sig, **state_summary}
            while len(_REV_HISTORY) > _REV_HISTORY_MAX:
                _REV_HISTORY.popitem(last=False)
        return _REV_COUNTER, changed


def _compute_delta(profile: str, since_rev: int | None, cur_rev: int, cur_windows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if since_rev is None:
        return None
    with _REV_LOCK:
        prev = _REV_HISTORY.get(since_rev)
        if prev is None:
            return {"since": since_rev, "expired": True}
        if prev.get("profile") != profile:
            # Never emit 'unchanged' or reuse partial state across different profiles (R07)!
            return {"since": since_rev, "profile_mismatch": True}
        if since_rev == cur_rev:
            return {"since": since_rev, "unchanged": True}
        prev_ids = {w["hwnd"]: w["t"] for w in prev.get("windows", [])}
        cur_ids = {w["hwnd"]: w["t"] for w in cur_windows}
        added = [t for h, t in cur_ids.items() if h not in prev_ids]
        removed = [t for h, t in prev_ids.items() if h not in cur_ids]
        changed = [t for h, t in cur_ids.items() if h in prev_ids and prev_ids[h] != t]
        return {
            "since": since_rev,
            "unchanged": not (added or removed or changed),
            "added": added[:8],
            "removed": removed[:8],
            "changed": changed[:8],
        }


def list_visible_windows(max_windows: int = 12, redact: bool = True) -> list[dict[str, Any]]:
    import win32gui
    import win32process

    enable_dpi_awareness()
    results: list[dict[str, Any]] = []
    dwm = ctypes.windll.dwmapi

    def _is_cloaked(hwnd: int) -> bool:
        try:
            cloaked = ctypes.c_int(0)
            res = dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            return res == 0 and cloaked.value != 0
        except Exception:
            return False

    def _cb(hwnd: int, _extra: Any) -> bool:
        if len(results) >= max_windows:
            return False
        if not win32gui.IsWindowVisible(hwnd) or _is_cloaked(hwnd):
            return True
        title = win32gui.GetWindowText(hwnd).strip()
        if not title:
            return True
        cls = win32gui.GetClassName(hwnd)
        if cls in ("Progman", "WorkerW", "Shell_TrayWnd", "Windows.UI.Core.CoreWindow"):
            return True
        if "AntigravitySkydive" in title:
            return True
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        if (r - l) < 80 or (b - t) < 50:
            return True
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        pname = ""
        try:
            pname = psutil.Process(pid).name()
        except Exception:
            pass
        results.append(
            {"hwnd": int(hwnd), "pid": int(pid), "app": pname, "t": _redact_title(title, 48) if redact else title[:60], "min": bool(win32gui.IsIconic(hwnd))}
        )
        return True

    win32gui.EnumWindows(_cb, None)
    return results


def get_monitors() -> list[dict[str, Any]]:
    import win32api

    enable_dpi_awareness()
    monitors: list[dict[str, Any]] = []
    for idx, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors()):
        info = win32api.GetMonitorInfo(hmon)
        x, y, r, b = rect
        dpi_x = ctypes.c_uint(96)
        dpi_y = ctypes.c_uint(96)
        try:
            ctypes.windll.shcore.GetDpiForMonitor(int(hmon), 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        except Exception:
            pass
        monitors.append({"i": idx, "rect": [int(x), int(y), int(r - x), int(b - y)], "dpi": int(dpi_x.value or 96), "primary": bool(info.get("Flags", 0) & 1)})
    return monitors


def get_open_explorer_paths() -> list[str]:
    import pythoncom
    import win32com.client

    paths: list[str] = []
    pythoncom.CoInitialize()
    try:
        shell = win32com.client.Dispatch("Shell.Application")
        for win in shell.Windows():
            try:
                p = str(win.Document.Folder.Self.Path)
                if p and p not in paths:
                    paths.append(p)
            except Exception:
                pass
    except Exception:
        pass
    finally:
        pythoncom.CoUninitialize()
    return paths


def get_clipboard_preview(max_chars: int = 120) -> dict[str, Any]:
    import win32clipboard
    import win32con

    try:
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
                data = str(win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT))
                return {"kind": "text", "length": len(data), "preview": data[:max_chars] + ("…" if len(data) > max_chars else "")}
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_HDROP):
                return {"kind": "files", "count": len(list(win32clipboard.GetClipboardData(win32con.CF_HDROP))[:5])}
            if win32clipboard.IsClipboardFormatAvailable(win32con.CF_DIB):
                return {"kind": "image"}
            return {"kind": "empty"}
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        return {"kind": "unavailable"}


def get_recent_files(limit: int = 5) -> list[dict[str, str]]:
    recent_dir = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Recent"
    if not recent_dir.exists():
        return []
    lnks = sorted((p for p in recent_dir.glob("*.lnk") if p.is_file()), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    return [{"name": p.stem[:60]} for p in lnks]


def get_system_health(include_gpu: bool = False) -> dict[str, Any]:
    global _HEALTH_CACHE
    now = time.monotonic()
    if _HEALTH_CACHE and (now - _HEALTH_CACHE[0]) <= _HEALTH_TTL_S and (not include_gpu or "gpu" in _HEALTH_CACHE[1]):
        return dict(_HEALTH_CACHE[1])
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(os.environ.get("SystemDrive", "C:\\") + "\\")
    batt = psutil.sensors_battery()
    data: dict[str, Any] = {
        "cpu_pct": psutil.cpu_percent(interval=0.0),
        "ram_used_gb": round(mem.used / (1024**3), 1),
        "ram_total_gb": round(mem.total / (1024**3), 1),
        "ram_pct": mem.percent,
        "disk_c_free_gb": round(disk.free / (1024**3), 1),
        "batt_pct": round(batt.percent) if batt else None,
        "plugged": bool(batt.power_plugged) if batt else None,
    }
    if include_gpu:
        try:
            proc = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader"],
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=2.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            data["gpu"] = proc.stdout.strip()[:120] if proc.returncode == 0 else None
        except Exception:
            data["gpu"] = None
    _HEALTH_CACHE = (now, data)
    return dict(data)


def get_pc_context(
    profile: str = "quick",
    since_revision: int | None = None,
    include_recent: bool = False,
    include_clipboard: bool = False,
    clipboard_consent_token: str | None = None,
    recent_consent_token: str | None = None,
    include_system: bool = False,
    include_gpu: bool = False,
    max_windows: int = 12,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Profiled PC context with strict pause redaction, one-time consent tokens, and full/delta separation."""
    prof = (profile or "quick").strip().lower()
    if prof not in ("quick", "normal", "deep"):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "profile must be quick, normal, or deep"}

    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, pause_meta = g.get_effective_pause()

    # R05: When paused, return ONLY sanitized non-private health status!
    if paused:
        if include_clipboard or include_recent:
            return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": "sensitive_read_blocked_while_paused", "requires_user": True}
        return {
            "ok": True,
            "code": ErrorCode.OK.value,
            "profile": prof,
            "session": g.session_id,
            "paused": True,
            "pause_src": pause_meta.get("source"),
            "pause_reason": pause_reason[:80],
            "redacted": True,
        }

    # R05: Sensitive reads REQUIRE host-external one-time consent token (include_* flag alone is NOT permission!)
    if include_clipboard:
        ok_cb, cb_reason, cb_meta = g.inspect_and_consume_consent(clipboard_consent_token, "clipboard", "*")
        if not ok_cb:
            cb_code = ErrorCode.CLIPBOARD_EXPIRED.value if cb_reason == "token_expired" else (
                ErrorCode.CLIPBOARD_DENIED.value if cb_reason in ("token_denied", "token_revoked") else ErrorCode.PERMISSION_REQUIRED.value
            )
            return {
                "ok": False,
                "blocked": True,
                "action_status": ActionStatus.PERMISSION_REQUIRED.value,
                "code": cb_code,
                "reason": f"clipboard_{cb_reason}",
                "consent_status": cb_meta,
                "requires_user": True,
            }
    if include_recent:
        ok_rc, rc_reason, rc_meta = g.inspect_and_consume_consent(recent_consent_token, "recent_files", "*")
        if not ok_rc:
            return {
                "ok": False,
                "blocked": True,
                "action_status": ActionStatus.PERMISSION_REQUIRED.value,
                "code": ErrorCode.PERMISSION_REQUIRED.value,
                "reason": f"recent_files_{rc_reason}",
                "consent_status": rc_meta,
                "requires_user": True,
            }

    def _build_quick_full() -> dict[str, Any]:
        hwnd = ad.win32.get_foreground_hwnd()
        title = ad.win32.get_window_title(hwnd) if hwnd else ""
        pid, _pstart = ad.win32.get_window_pid_and_start(hwnd) if hwnd else (0, 0.0)
        app = ad.win32.get_window_process_name(pid) if pid else ""
        protected = is_protected_window_title(title)
        short_title = _redact_title(title, 48)
        sig = hashlib.sha1(f"{hwnd}|{pid}|{short_title}|{int(paused)}".encode("utf-8")).hexdigest()[:12]
        rev, changed = _next_revision("quick", sig, {"fg": short_title, "windows": []})
        return {
            "ok": True,
            "code": ErrorCode.OK.value,
            "profile": "quick",
            "session": g.session_id,
            "paused": False,
            "pause_src": pause_meta.get("source"),
            "rev": rev,
            "changed": changed,
            "fg": {"hwnd": hwnd, "pid": pid, "app": app, "title": short_title, "protected": protected},
        }

    # Cache ONLY full quick observations (NEVER compressed unchanged deltas — R07!)
    fg_hwnd = ad.win32.get_foreground_hwnd()
    q_key = ("quick_full", g.session_id, fg_hwnd, paused, g._armed_generation)
    quick_full, q_hit = _coalesce_call(q_key, ttl_s=0.15, fn=_build_quick_full)

    if prof == "quick" and not (include_clipboard or include_recent or include_system):
        if since_revision is not None and since_revision == quick_full["rev"]:
            with _REV_LOCK:
                prev_entry = _REV_HISTORY.get(since_revision)
            if prev_entry and prev_entry.get("profile") == "quick":
                return {"ok": True, "code": ErrorCode.OK.value, "profile": "quick", "paused": False, "rev": quick_full["rev"], "unchanged": True, "cache_hit": q_hit}
        out = dict(quick_full)
        out["cache_hit"] = q_hit
        return out

    # Normal profile: ALWAYS built from quick_full (guaranteed 'fg' key — fixes R07 KeyError!)
    if prof == "normal" and not (include_clipboard or include_recent or include_system):
        n_key = ("normal_full", g.session_id, fg_hwnd, paused, int(max_windows), g._armed_generation)

        def _build_norm_full() -> dict[str, Any]:
            wins = list_visible_windows(max_windows=min(int(max_windows), 20), redact=True)
            sig = hashlib.sha1(f"{fg_hwnd}|{len(wins)}|".encode("utf-8") + ",".join(str(w["hwnd"]) + w["t"] for w in wins).encode("utf-8")).hexdigest()[:12]
            rev, changed = _next_revision("normal", sig, {"fg": quick_full["fg"]["title"], "windows": wins})
            return {
                **quick_full,
                "profile": "normal",
                "rev": rev,
                "changed": changed,
                "windows": wins,
                "monitors": get_monitors(),
                "explorer": get_open_explorer_paths()[:6],
                "tools": {"es": bool(ES_EXE), "rg": bool(RG_EXE), "fd": bool(FD_EXE), "jq": bool(JQ_EXE)},
            }

        norm_full, n_hit = _coalesce_call(n_key, ttl_s=0.5, fn=_build_norm_full)
        out = dict(norm_full)
        out["cache_hit"] = n_hit
        delta = _compute_delta("normal", since_revision, norm_full["rev"], norm_full["windows"])
        if delta is not None:
            out["delta"] = delta
            if delta.get("unchanged"):
                out.pop("windows", None)
        return out

    # Deep or explicit consented fields
    wins = list_visible_windows(max_windows=min(int(max_windows), 25), redact=True)
    d_sig = hashlib.sha1(f"deep|{fg_hwnd}|{len(wins)}|{int(include_system)}|{int(include_gpu)}".encode("utf-8")).hexdigest()[:12]
    d_rev, d_changed = _next_revision("deep", d_sig, {"fg": quick_full["fg"]["title"], "windows": wins})
    result: dict[str, Any] = {
        **quick_full,
        "profile": prof,
        "rev": d_rev,
        "changed": d_changed,
        "windows": wins,
        "monitors": get_monitors(),
        "explorer": get_open_explorer_paths()[:8],
        "tools": {"es": bool(ES_EXE), "rg": bool(RG_EXE), "fd": bool(FD_EXE), "jq": bool(JQ_EXE), "apps": sorted(APP_REGISTRY.keys())},
    }
    if include_system or prof == "deep":
        result["system"] = get_system_health(include_gpu=include_gpu)
    if prof == "deep":
        mems = list_memories(limit=10)
        result["memory_keys"] = [{"c": m["category"], "k": m["key"]} for m in mems]
    if include_clipboard:
        result["clipboard"] = get_clipboard_preview(max_chars=120)
    if include_recent:
        result["recent_files"] = get_recent_files(limit=5)
    delta = _compute_delta(prof, since_revision, result["rev"], wins)
    if delta is not None:
        result["delta"] = delta
    return result


def clipboard_consent(
    action: str = "status",
    token: str | None = None,
    ttl_s: int = 120,
    timeout_s: int = 45,
    max_chars: int = 120,
    *,
    gate: GateService | None = None,
    consent_prompter: Any = None,
    reader: Any = None,
) -> dict[str, Any]:
    """Visible one-time clipboard consent lifecycle (status / request / read / revoke). No silent reads."""
    g = gate or get_gate()
    act = (action or "status").strip().lower()
    paused, pause_reason, _ = g.get_effective_pause()

    if act == "status":
        st = g.get_consent_status("clipboard", "*")
        return {
            "ok": True,
            "code": ErrorCode.OK.value,
            "action_status": ActionStatus.BLOCKED.value if paused else (ActionStatus.PERMISSION_REQUIRED.value if not st.get("has_active_token") else ActionStatus.TARGET_FOUND.value),
            "paused": paused,
            "pause_reason": pause_reason if paused else "",
            "session": g.session_id,
            "consent": st,
        }

    if act == "revoke":
        count = g.revoke_consent("clipboard")
        show_status_banner(f"Clipboard consent revoked ({count})", status="paused", duration_ms=2200)
        return {"ok": True, "code": ErrorCode.OK.value, "action_status": ActionStatus.VERIFIED.value, "revoked": count, "consent": g.get_consent_status("clipboard", "*")}

    if paused:
        return {
            "ok": False,
            "blocked": True,
            "action_status": ActionStatus.BLOCKED.value,
            "code": ErrorCode.PAUSED.value,
            "reason": pause_reason or "paused",
            "requires_user": True,
        }

    if act == "request":
        ttl = max(10, min(int(ttl_s), 600))
        to_s = max(5, min(int(timeout_s), 300))
        prompter = consent_prompter or request_user_consent
        prompt_res = prompter(
            "Allow one-time clipboard read?",
            f"PC-Brain (session {g.session_id}) requests a SINGLE-USE clipboard preview (max {max(1, min(int(max_chars), 500))} chars). Expires in {ttl}s. Press Esc or Deny to block.",
            risk="medium",
            timeout_seconds=to_s,
        )
        approved = bool(prompt_res and prompt_res.get("approved") is True)
        reason = str((prompt_res or {}).get("reason") or ("user_approved" if approved else "denied"))
        rec = g.record_consent_decision("clipboard", approved=approved, reason=reason, ttl_s=float(ttl), target="*")
        if approved:
            show_status_banner(f"Clipboard allowed once ({ttl}s)", status="listening", duration_ms=2600)
            return {
                "ok": True,
                "code": ErrorCode.OK.value,
                "action_status": ActionStatus.VERIFIED.value,
                "consent_status": "granted",
                "consent_token": rec["token"],
                "token_id_prefix": rec["token"][:8],
                "ttl_s": rec["ttl_s"],
                "expires_at": rec["expires_at"],
                "reason": reason,
                "session": g.session_id,
            }
        show_status_banner(f"Clipboard denied ({reason})", status="warning", duration_ms=2600)
        return {
            "ok": False,
            "blocked": True,
            "action_status": ActionStatus.PERMISSION_REQUIRED.value,
            "code": ErrorCode.CLIPBOARD_DENIED.value if reason != "consent_dialog_unavailable" else ErrorCode.PERMISSION_REQUIRED.value,
            "consent_status": "denied",
            "reason": reason,
            "requires_user": True,
        }

    if act == "read":
        ok_cb, cb_reason, cb_meta = g.inspect_and_consume_consent(token, "clipboard", "*")
        if not ok_cb:
            code = ErrorCode.CLIPBOARD_EXPIRED.value if cb_reason == "token_expired" else (
                ErrorCode.CLIPBOARD_DENIED.value if cb_reason in ("token_denied", "token_revoked") else ErrorCode.PERMISSION_REQUIRED.value
            )
            show_status_banner(f"Clipboard blocked ({cb_reason})", status="warning", duration_ms=2400)
            return {
                "ok": False,
                "blocked": True,
                "action_status": ActionStatus.PERMISSION_REQUIRED.value,
                "code": code,
                "reason": f"clipboard_{cb_reason}",
                "consent": cb_meta,
                "requires_user": True,
            }
        fn = reader or get_clipboard_preview
        clip = fn(max_chars=max(1, min(int(max_chars), 500)))
        show_status_banner("Clipboard read once (token consumed)", status="done", duration_ms=2400)
        return {
            "ok": True,
            "code": ErrorCode.OK.value,
            "action_status": ActionStatus.VERIFIED.value,
            "verified": True,
            "consent": cb_meta,
            "clipboard": clip,
        }

    return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "action must be status, request, read, or revoke"}
