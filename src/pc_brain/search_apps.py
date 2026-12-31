"""Guarded search (es.exe -> fd.exe, rg.exe), strict allowlist launcher, safe URLs, and window actions."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from .adapters import AdapterBundle, default_adapters
from .config import (
    ALLOWED_USER_ROOTS,
    APP_REGISTRY,
    ES_EXE,
    FD_EXE,
    RG_EXE,
    enable_dpi_awareness,
    is_protected_window_title,
    resolve_safe_path,
    validate_safe_url,
)
from .gate import GateService, get_gate
from .models import ErrorCode

_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MAX_OUTPUT_CHARS = 12000


def _check_gate(op: str, dry_run: bool, g: GateService, request_id: str | None, payload: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not dry_run and request_id:
        st, prev = g.check_idempotency(request_id, payload=payload)
        if st == "mismatch":
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "request_id_payload_mismatch"}
        if st == "duplicate":
            return {"ok": False, "code": ErrorCode.UNKNOWN_OUTCOME.value, "duplicate_blocked": True, "previous": prev}
    dec = g.authorize(op, dry_run=dry_run)
    if not dec.allowed:
        return {
            "ok": False,
            "blocked": True,
            "status": "blocked",
            "code": dec.code.value,
            "reason": dec.reason,
            "requires_user": dec.requires_user,
        }
    return None


def search_files(
    query: str,
    folder: str | None = None,
    extensions: list[str] | None = None,
    limit: int = 25,
    use_everything: bool = True,
) -> dict[str, Any]:
    """Search files within allowed user roots using Everything CLI (after health check) or fd.exe fallback."""
    limit = max(1, min(int(limit), 100))
    q = (query or "").strip()
    if folder:
        ok_p, root_p, reason = resolve_safe_path(folder, allowed_roots=ALLOWED_USER_ROOTS, must_exist=True)
        if not ok_p or root_p is None:
            return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value if "denied" in reason or "outside" in reason else ErrorCode.NOT_FOUND.value, "detail": reason, "files": []}
        roots = [root_p]
    else:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "explicit_folder_required_no_full_drive_scan", "files": []}

    es_err = "skipped"
    if use_everything and ES_EXE:
        cmd = [ES_EXE, "-n", str(limit), "-path", str(roots[0])]
        if extensions:
            ext_clause = "ext:" + ";".join(e.lstrip(".").lower() for e in extensions if e.strip())
            cmd.append(ext_clause)
        if q:
            cmd.append(q)
        try:
            proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3.0, creationflags=_NO_WIN)
            if proc.returncode == 0:
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()][:limit]
                safe_lines = [ln for ln in lines if resolve_safe_path(ln, allowed_roots=roots, allow_sensitive=False)[0]]
                return {"ok": True, "code": ErrorCode.OK.value, "engine": "everything_es", "count": len(safe_lines), "files": safe_lines}
            es_err = f"es_exit_{proc.returncode}"
        except subprocess.TimeoutExpired:
            es_err = "es_timeout"
        except Exception:
            es_err = "es_error"

    if not FD_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value, "engine": "none", "detail": f"es={es_err}, fd_missing", "files": []}

    files: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        cmd = [FD_EXE, "--absolute-path", "--ignore-case", "--max-results", str(limit)]
        if extensions:
            for e in extensions:
                clean = e.lstrip(".").strip()
                if clean:
                    cmd.extend(["-e", clean])
        cmd.extend([q if q else ".", str(root)])
        try:
            proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5.0, creationflags=_NO_WIN)
            out = proc.stdout[:_MAX_OUTPUT_CHARS]
            for ln in out.splitlines():
                ln = ln.strip()
                if ln and ln not in files and resolve_safe_path(ln, allowed_roots=roots, allow_sensitive=False)[0]:
                    files.append(ln)
                    if len(files) >= limit:
                        break
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": ErrorCode.TIMEOUT.value, "engine": "fd_fallback", "files": files}
        except Exception:
            continue

    return {"ok": True, "code": ErrorCode.OK.value, "engine": "fd_fallback", "es_status": es_err, "count": len(files), "files": files[:limit]}


def search_text(
    query: str,
    folder: str,
    glob: str | None = None,
    limit: int = 40,
) -> dict[str, Any]:
    """Scoped ripgrep search respecting .gitignore and excluding secrets."""
    if not RG_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value, "detail": "rg.exe missing", "matches": []}
    ok_p, target, reason = resolve_safe_path(folder, allowed_roots=ALLOWED_USER_ROOTS, must_exist=True)
    if not ok_p or target is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value if "denied" in reason or "outside" in reason else ErrorCode.NOT_FOUND.value, "detail": reason, "matches": []}
    limit = max(1, min(int(limit), 100))
    cmd = [
        RG_EXE,
        "--line-number",
        "--no-heading",
        "--color",
        "never",
        "--ignore-case",
        "--max-count",
        "5",
        "--glob",
        "!.env*",
        "--glob",
        "!*.key",
        "--glob",
        "!*.pem",
        "--glob",
        "!*.pfx",
    ]
    if glob:
        cmd.extend(["--glob", glob])
    cmd.extend(["--", query, str(target)])
    try:
        proc = subprocess.run(cmd, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6.0, creationflags=_NO_WIN)
        matches = []
        for ln in proc.stdout[:_MAX_OUTPUT_CHARS].splitlines():
            if not ln.strip():
                continue
            matches.append(ln[:240])
            if len(matches) >= limit:
                break
        return {"ok": True, "code": ErrorCode.OK.value, "engine": "ripgrep", "count": len(matches), "matches": matches}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": ErrorCode.TIMEOUT.value, "matches": []}
    except Exception as exc:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": str(exc)[:120], "matches": []}


def open_target(
    target: str,
    args: list[str] | None = None,
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Open an allowlisted app alias, validated safe local file/folder, or safe http(s) URL.

    ALL launches pass through GateService (paused = blocked!). Arbitrary executables are denied.
    """
    ad = adapters or default_adapters()
    g = gate or get_gate()
    payload = {"op": "open_target", "target": target, "args": args or []}
    # URLs share a single idempotency key regardless of which launcher was used.
    if "://" in (target or ""):
        return open_url(target, dry_run=dry_run, request_id=request_id, adapters=ad, gate=g)
    blocked = _check_gate("open_target", dry_run, g, request_id, payload=payload)
    if blocked:
        return blocked

    raw = (target or "").strip()
    if not raw:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "empty_target"}
    lower = raw.lower()

    # 1. Strict allowlisted app alias
    if lower in APP_REGISTRY:
        exe = APP_REGISTRY[lower]
        safe_args: list[str] = []
        for a in args or []:
            sa = str(a)
            if "\x00" in sa or len(sa) > 512:
                return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "invalid_arg"}
            safe_args.append(sa)
        if dry_run:
            return {"ok": True, "status": "dry_run", "code": ErrorCode.DRY_RUN.value, "kind": "app", "alias": lower}
        with g.acquire_writer(timeout_s=0.5) as got:
            if not got:
                return {"ok": False, "blocked": True, "code": ErrorCode.OWNER_BUSY.value}
            again = _check_gate("open_target", False, g, request_id, payload=payload)
            if again:
                return again
            pid = ad.launcher.popen([exe, *safe_args])
            res = {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "kind": "app", "alias": lower, "pid": pid}
            g.record_idempotency(request_id, res, payload=payload)
        return res

    # 2. URL handling (strict http/https only)
    if "://" in lower or lower.startswith(("javascript:", "file:", "data:", "ms-", "cmd:", "powershell:")):
        return open_url(raw, browser="chrome", dry_run=dry_run, request_id=request_id, adapters=ad, gate=g)

    # 3. Safe local file/folder inside allowed roots (blocks UNC, traversal, symlinks/junctions, secrets, .exe/.bat/.ps1!)
    ok_p, resolved, reason = resolve_safe_path(raw, allowed_roots=ALLOWED_USER_ROOTS, must_exist=True, allow_sensitive=False)
    if not ok_p or resolved is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value if "denied" in reason or "outside" in reason else ErrorCode.NOT_FOUND.value, "detail": reason}
    if resolved.is_file() and resolved.suffix.lower() in {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".scr", ".msi", ".reg"}:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "arbitrary_executable_denied", "requires_user": True}
    if dry_run:
        return {"ok": True, "status": "dry_run", "code": ErrorCode.DRY_RUN.value, "kind": "path", "path": str(resolved)}
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "code": ErrorCode.OWNER_BUSY.value}
        again = _check_gate("open_target", False, g, request_id, payload=payload)
        if again:
            return again
        if resolved.is_dir():
            ad.launcher.popen([APP_REGISTRY.get("explorer", "explorer.exe"), str(resolved)])
        else:
            os.startfile(str(resolved))
        res = {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "kind": "path", "path": str(resolved)}
        g.record_idempotency(request_id, res, payload=payload)
    return res


def open_url(
    url: str,
    browser: str = "auto",
    new_window: bool = False,
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    ad = adapters or default_adapters()
    g = gate or get_gate()
    from .visible_search import plain_search_url, search
    from . import security_guard
    if security_guard.sensitive(url):
        return security_guard.blocked()
    if not new_window and (intent := plain_search_url(url)):
        return search(*intent, browser, adapters=ad, gate=g, dry_run=dry_run, request_id=request_id)
    if browser == "auto":
        browser = "chrome"
    payload = {"op": "open_url", "url": url, "browser": browser, "new_window": new_window}
    blocked = _check_gate("open_url", dry_run, g, request_id, payload=payload)
    if blocked:
        return blocked
    ok_u, safe_url, reason = validate_safe_url(url)
    if not ok_u:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": reason}
    b = (browser or "chrome").strip().lower()
    if b not in ("chrome", "brave", "edge") or b not in APP_REGISTRY:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "browser_must_be_allowlisted"}
    if dry_run:
        return {"ok": True, "status": "dry_run", "code": ErrorCode.DRY_RUN.value, "browser": b, "url": safe_url}
    argv = [APP_REGISTRY[b]]
    if new_window:
        argv.append("--new-window")
    argv.append(safe_url)
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "code": ErrorCode.OWNER_BUSY.value}
        again = _check_gate("open_url", False, g, request_id, payload=payload)
        if again:
            return again
        ad.launcher.popen(argv)
        res = {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "browser": b, "url": safe_url}
        g.record_idempotency(request_id, res, payload=payload)
    return res


def youtube_search(
    query: str,
    browser: str = "auto",
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    from .visible_search import search
    return search("youtube", query, browser, dry_run=dry_run, request_id=request_id,
                  adapters=adapters, gate=gate)


def _find_hwnd(target: str) -> int | None:
    return default_adapters().win32.find_hwnd_by_title(target)


def _focus_window(hwnd, ad, gate):
    """Windows may decline background activation. Verify every focus request."""
    import win32con
    import win32gui
    from .input_control import _snapshot_baseline_down_vks, _target_window_guard

    win = ad.win32
    previous = win.get_foreground_hwnd()
    identity = win.get_window_pid_and_start(hwnd)
    cursor = win.get_cursor_pos()

    def unchanged():
        return (not gate.get_effective_pause()[0] and win.get_foreground_hwnd() == previous
                and win.get_window_pid_and_start(hwnd) == identity and win.get_cursor_pos() == cursor
                and not _snapshot_baseline_down_vks(ad) and _target_window_guard(hwnd, ad)[0]
                and _target_window_guard(previous, ad)[0])

    def acquired():
        for _ in range(15):
            if gate.get_effective_pause()[0] or win.get_window_pid_and_start(hwnd) != identity:
                return False
            active = win.get_foreground_hwnd()
            if active == hwnd:
                return True
            if active and active != previous:
                return False
            ad.clock.sleep(.008)
        return False

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    if win.get_foreground_hwnd() == previous and not gate.get_effective_pause()[0]:
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
    if acquired():
        return True
    focus = getattr(win, "focus_window_root", None)
    if not focus or not previous or not all(identity) or not unchanged():
        return False
    supported = ("brave.exe", "chrome.exe", "msedge.exe", "antigravity.exe", "chatgpt.exe", "codex.exe")
    if win.get_window_process_name(identity[0]).casefold() not in supported:
        return False
    try:
        focus(hwnd, identity[0], unchanged)
    except Exception:
        return False
    return acquired()


def window_action(
    action: str,
    title_or_hwnd: str,
    x: int | None = None,
    y: int | None = None,
    width: int | None = None,
    height: int | None = None,
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    import win32api
    import win32con
    import win32gui

    ad = adapters or default_adapters()
    g = gate or get_gate()
    act = (action or "").strip().lower()
    payload = {"op": act, "target": title_or_hwnd, "bounds": [x, y, width, height]}
    blocked = _check_gate("window_close" if act == "close" else "window_action", dry_run, g, request_id, payload=payload)
    if blocked:
        return blocked

    enable_dpi_awareness()
    hwnd = ad.win32.find_hwnd_by_title(title_or_hwnd)
    if not hwnd:
        return {"ok": False, "code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "window_not_found"}
    title = ad.win32.get_window_title(hwnd)
    if act == "close" and is_protected_window_title(title):
        return {"ok": False, "blocked": True, "code": ErrorCode.PERMISSION_REQUIRED.value, "reason": "closing_protected_window_requires_user", "requires_user": True}
    if dry_run:
        return {"ok": True, "status": "dry_run", "code": ErrorCode.DRY_RUN.value, "action": act, "hwnd": int(hwnd)}

    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "code": ErrorCode.OWNER_BUSY.value}
        again = _check_gate("window_action", False, g, request_id, payload=payload)
        if again:
            return again
        if act == "focus":
            if not _focus_window(hwnd, ad, g):
                if g.get_effective_pause()[0]:
                    return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": "paused"}
                return {"ok": False, "blocked": True, "code": ErrorCode.TARGET_CHANGED.value, "reason": "focus_refused"}
        elif act == "minimize":
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        elif act == "maximize":
            win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
        elif act == "restore":
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif act in ("snap_left", "snap_right"):
            mon = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
            wx, wy, wr, wb = win32api.GetMonitorInfo(mon)["Work"]
            ww, wh = (wr - wx) // 2, wb - wy
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(hwnd, int(wx if act == "snap_left" else wx + ww), int(wy), int(ww), int(wh), True)
        elif act == "move_resize":
            rx, ry, rr, rb = win32gui.GetWindowRect(hwnd)
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.MoveWindow(
                hwnd,
                int(rx if x is None else x),
                int(ry if y is None else y),
                int((rr - rx) if width is None else width),
                int((rb - ry) if height is None else height),
                True,
            )
        elif act == "close":
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        else:
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": f"Unsupported action: {action}"}

        res = {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "action": act, "hwnd": int(hwnd)}
        g.record_idempotency(request_id, res, payload=payload)
    return res
