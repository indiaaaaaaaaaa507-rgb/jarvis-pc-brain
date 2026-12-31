"""Hardened screen understanding: strict target validation, memory-only default capture,
Windows.Media.Ocr language checks, password-field guard, SoM UIA+OCR merge, and tile-hash diff."""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .adapters import AdapterBundle, browser_window, default_adapters, get_monitors_safe, is_window_elevated_safe
from .config import (
    enable_dpi_awareness,
    get_screenshot_dir,
    is_protected_window_title,
    resolve_safe_path,
)
from .coords import find_monitor_for_rect
from .gate import GateService, get_gate
from .models import ActionStatus, Element, ErrorCode, Observation
from .overlay_bridge import show_target_marker

_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_SNAPSHOT_TTL_S = 8.0
MAX_DEBUG_RETENTION = 5

_ACTIONABLE_TYPES = {
    "Button",
    "Edit",
    "MenuItem",
    "TabItem",
    "Hyperlink",
    "ListItem",
    "TreeItem",
    "ComboBox",
    "CheckBox",
    "RadioButton",
    "Slider",
    "SplitButton",
    "Document",
}

# In-memory observation cache (no raw screenshots persisted by default!)
_OBS_LOCK = threading.Lock()
_OBS_STORE: dict[str, Observation] = {}
_UIA_CACHE: dict[tuple[Any, ...], tuple[float, Observation]] = {}
_UIA_CACHE_TTL_S = 1.5
_LATEST_OBS_ID: str | None = None
_OBS_REV = 0
_MAX_OBS_HISTORY = 12

# In-memory screen-diff baselines keyed by region/window tuple
_BASELINE_LOCK = threading.Lock()
_BASELINES: dict[str, np.ndarray] = {}

# OCR available languages cache (60s TTL)
_OCR_LANG_CACHE: tuple[float, list[str]] | None = None

_WIN_OCR_PS = r"""
param([string]$ImgPath, [string]$LangTag = '')
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}

$engine = $null
if ($LangTag) {
    $langObj = [Windows.Globalization.Language]::new($LangTag)
    if ([Windows.Media.Ocr.OcrEngine]::IsLanguageSupported($langObj)) {
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langObj)
    } else {
        Write-Output '{"ok":false,"code":"UNSUPPORTED_LANGUAGE"}'
        exit 0
    }
} else {
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
    if (-not $engine) {
        $langObj = [Windows.Globalization.Language]::new('en-US')
        $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($langObj)
    }
}
if (-not $engine) {
    Write-Output '{"ok":false,"code":"OCR_UNAVAILABLE"}'
    exit 0
}

$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImgPath)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocrResult = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($line in $ocrResult.Lines) {
        $minX = [double]::MaxValue; $minY = [double]::MaxValue
        $maxX = 0.0; $maxY = 0.0
        $words = @()
        foreach ($w in $line.Words) {
            $br = $w.BoundingRect
            if ($br.X -lt $minX) { $minX = $br.X }
            if ($br.Y -lt $minY) { $minY = $br.Y }
            if (($br.X + $br.Width) -gt $maxX) { $maxX = $br.X + $br.Width }
            if (($br.Y + $br.Height) -gt $maxY) { $maxY = $br.Y + $br.Height }
            $words += @{ t = $w.Text; x = [int][math]::Round($br.X); y = [int][math]::Round($br.Y); w = [int][math]::Round($br.Width); h = [int][math]::Round($br.Height) }
        }
        if ($words.Count -gt 0) {
            $lines += @{
                text = $line.Text
                x = [int][math]::Round($minX)
                y = [int][math]::Round($minY)
                w = [int][math]::Round($maxX - $minX)
                h = [int][math]::Round($maxY - $minY)
                words = $words
            }
        }
    }
    ConvertTo-Json -InputObject @{ ok = $true; lang = $engine.RecognizerLanguage.LanguageTag; lines = $lines } -Depth 6 -Compress
} finally {
    $stream.Dispose()
}
"""


def clear_vision_caches() -> None:
    with _OBS_LOCK:
        _OBS_STORE.clear()
        _UIA_CACHE.clear()
        global _LATEST_OBS_ID
        _LATEST_OBS_ID = None
    with _BASELINE_LOCK:
        _BASELINES.clear()


def get_available_ocr_languages(force_refresh: bool = False) -> list[str]:
    """Enumerate installed Windows.Media.Ocr language tags (60s TTL cache)."""
    global _OCR_LANG_CACHE
    now = time.monotonic()
    if not force_refresh and _OCR_LANG_CACHE and (now - _OCR_LANG_CACHE[0]) <= 60.0:
        return list(_OCR_LANG_CACHE[1])
    ps_cmd = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime;"
        "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime];"
        "([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }) -join ','"
    )
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=6.0,
            creationflags=_NO_WIN,
        )
        langs = [t.strip() for t in proc.stdout.strip().split(",") if t.strip()]
    except Exception:
        langs = []
    _OCR_LANG_CACHE = (now, langs)
    return list(langs)


def resolve_ocr_lang(requested: str | None) -> tuple[bool, str | None, str]:
    """Validate requested OCR language without silently substituting another language."""
    if not requested:
        return True, None, "ok"
    req = requested.strip().lower()
    alias = {"en": "en-US", "english": "en-US", "hi": "hi-IN", "hindi": "hi-IN"}.get(req, requested.strip())
    avail = get_available_ocr_languages()
    if not avail:
        return False, None, ErrorCode.OCR_UNAVAILABLE.value
    for tag in avail:
        if tag.lower() == alias.lower() or tag.lower().startswith(req + "-"):
            return True, tag, "ok"
    return False, None, ErrorCode.UNSUPPORTED_LANGUAGE.value


def store_observation(obs: Observation) -> None:
    global _LATEST_OBS_ID
    with _OBS_LOCK:
        _OBS_STORE[obs.snapshot_id] = obs
        _LATEST_OBS_ID = obs.snapshot_id
        while len(_OBS_STORE) > _MAX_OBS_HISTORY:
            oldest_key = next(iter(_OBS_STORE))
            _OBS_STORE.pop(oldest_key, None)


def get_observation(snapshot_id: str | None = None) -> Observation | None:
    with _OBS_LOCK:
        sid = snapshot_id or _LATEST_OBS_ID
        if not sid:
            return None
        return _OBS_STORE.get(sid)


def _next_obs_rev() -> int:
    global _OBS_REV
    with _OBS_LOCK:
        _OBS_REV += 1
        return _OBS_REV


def _resolve_target_strict(
    window_title: str | None,
    region: list[int] | None,
    ad: AdapterBundle,
) -> tuple[bool, dict[str, Any]]:
    """STRICT target resolution.

    NEVER falls back silently to full-screen desktop capture when a requested window is missing/minimized!
    """
    enable_dpi_awareness()
    if region is not None:
        if len(region) != 4:
            return False, {"code": ErrorCode.INVALID_INPUT.value, "detail": "region must be [x, y, w, h]"}
        rx, ry, rw, rh = [int(v) for v in region]
        if rw < 10 or rh < 10:
            return False, {"code": ErrorCode.INVALID_INPUT.value, "detail": "region too small"}
        vx, vy, vw, vh = ad.win32.get_virtual_desktop()
        cl = max(rx, vx)
        ct = max(ry, vy)
        cr = min(rx + rw, vx + vw)
        cb = min(ry + rh, vy + vh)
        if cr - cl < 10 or cb - ct < 10:
            return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "region outside virtual desktop"}
        fg = ad.win32.get_foreground_hwnd()
        fg_title = ad.win32.get_window_title(fg) if fg else ""
        if is_protected_window_title(fg_title) or ad.win32.is_focused_password_field():
            return False, {"code": ErrorCode.PROTECTED_TARGET.value, "detail": "protected_or_password_window", "requires_user": True}
        # R05: Explicit region MUST stay inside the authorized foreground target window!
        if fg and ad.win32.is_window_valid(fg):
            fx, fy, fw, fh = ad.win32.get_window_rect(fg)
            if fw >= 20 and fh >= 20:
                cl = max(cl, fx)
                ct = max(ct, fy)
                cr = min(cr, fx + fw)
                cb = min(cb, fy + fh)
                if cr - cl < 10 or cb - ct < 10:
                    return False, {"code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "region_outside_authorized_window"}
        return True, {"x": cl, "y": ct, "w": cr - cl, "h": cb - ct, "hwnd": fg, "title": fg_title}

    if window_title:
        hwnd = ad.win32.find_hwnd_by_title(window_title)
        if not hwnd or not ad.win32.is_window_valid(hwnd):
            return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "requested_window_not_found"}
        if ad.win32.is_window_minimized(hwnd):
            return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "requested_window_minimized"}
    else:
        hwnd = ad.win32.get_foreground_hwnd()
        if not hwnd or not ad.win32.is_window_valid(hwnd):
            return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "no_active_window"}
        if ad.win32.is_window_minimized(hwnd):
            return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "active_window_minimized"}

    title = ad.win32.get_window_title(hwnd)
    if is_protected_window_title(title) or (hwnd == ad.win32.get_foreground_hwnd() and ad.win32.is_focused_password_field()):
        return False, {"code": ErrorCode.PROTECTED_TARGET.value, "detail": "protected_or_password_window", "requires_user": True}

    x, y, w, h = ad.win32.get_window_rect(hwnd)
    if w < 40 or h < 40:
        return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "window_rect_invalid"}

    vx, vy, vw, vh = ad.win32.get_virtual_desktop()
    cl = max(x, vx)
    ct = max(y, vy)
    cr = min(x + w, vx + vw)
    cb = min(y + h, vy + vh)
    if cr - cl < 40 or cb - ct < 40:
        return False, {"code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "window_offscreen"}

    return True, {"x": int(cl), "y": int(ct), "w": int(cr - cl), "h": int(cb - ct), "hwnd": int(hwnd), "title": title}


def client_to_screen_px(client_x: int, client_y: int, client_rect_screen: tuple[int, int, int, int]) -> tuple[int, int]:
    """Convert window-client pixel coordinates to physical screen coordinates."""
    return int(client_rect_screen[0] + client_x), int(client_rect_screen[1] + client_y)


def scale_rect_dpi(rect_px: tuple[int, int, int, int], from_dpi: int, to_dpi: int) -> tuple[int, int, int, int]:
    """Pure DPI scaling helper (verified across 100/125/150/175% fixtures)."""
    ratio = max(to_dpi, 48) / max(from_dpi, 48)
    x, y, w, h = rect_px
    return (
        int(round(x * ratio)),
        int(round(y * ratio)),
        int(round(w * ratio)),
        int(round(h * ratio)),
    )


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, aw, ah = a
    bx1, by1, bw, bh = b
    ax2, ay2 = ax1 + aw, ay1 + ah
    bx2, by2 = bx1 + bw, by1 + bh
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
    if inter == 0:
        return 0.0
    union = aw * ah + bw * bh - inter
    return inter / max(union, 1)


def merge_uia_and_ocr_elements(
    uia_elements: list[Element],
    ocr_lines: list[dict[str, Any]],
    max_elements: int = 60,
    revision: int = 1,
) -> list[Element]:
    """Merge UIA and OCR boxes by overlap & label similarity; skip decorative OCR duplicates."""
    merged: list[Element] = []
    for el in uia_elements:
        if len(merged) >= max_elements:
            break
        merged.append(el)

    next_id = len(merged) + 1
    for ln in ocr_lines:
        if len(merged) >= max_elements:
            break
        text = str(ln.get("text", "")).strip()
        # Skip single-char noise / decorative punctuation
        if len(text) < 2 or not any(ch.isalnum() for ch in text):
            continue
        box = (int(ln["x"]), int(ln["y"]), max(1, int(ln["w"])), max(1, int(ln["h"])))
        cx = box[0] + box[2] // 2
        cy = box[1] + box[3] // 2
        tl = text.lower()

        dup = False
        for existing in merged:
            ov = _iou(box, existing.bounds_px)
            close = abs(cx - existing.cx) < 18 and abs(cy - existing.cy) < 12
            name_sim = tl in existing.short_name.lower() or existing.short_name.lower() in tl
            if ov >= 0.45 or (close and name_sim):
                if existing.source == "uia" and name_sim:
                    existing.source = "merged"
                dup = True
                break
        if dup:
            continue

        merged.append(
            Element(
                local_id=next_id,
                role="OCRText",
                short_name=text[:60],
                bounds_px=box,
                enabled=True,
                visible=True,
                source="ocr",
                confidence=0.82,
                clickable=True,
                revision=revision,
            )
        )
        next_id += 1
    return merged


def _native_elements(ad, hwnd, pid, bounds, revision, limit, actionable, timeout):
    from .adapters import RealWin32Adapter
    from .windows_engine import view
    if not isinstance(ad.win32, RealWin32Adapter):
        return None
    result = view.call("scan", hwnd=hwnd, pid=pid, timeout=max(0.2, min(timeout, 4)))
    if not result or not result.get("ok") or not result["rows"]:
        return None
    x0, y0, width, height = bounds
    seen, items = set(), []
    for row in result["rows"]:
        role, name = row["role"], row["name"]
        x, y, w, h = row["rect"]
        if not (x0 <= x + w // 2 < x0 + width and y0 <= y + h // 2 < y0 + height):
            continue
        active = role in _ACTIONABLE_TYPES
        key = (name, (x + w // 2) // 8, (y + h // 2) // 8)
        if key in seen or (not active and actionable):
            continue
        seen.add(key)
        items.append(Element(local_id=len(items)+1, role=role, short_name=name[:100],
                             bounds_px=(x, y, w, h), enabled=row["enabled"], visible=True,
                             source="uia", runtime_id=row["id"], clickable=active, revision=revision))
        if len(items) >= limit:
            break
    return (items, result["truncated"] or len(items) >= limit, (view.generation, result["revision"])) if items else None


def native_current(obs):
    if obs.native_stamp is None:
        return True
    from .windows_engine import view
    generation, revision = obs.native_stamp
    reply = view.call("revision", generation=generation, timeout=0.25) if revision >= 0 else None
    return bool(reply and reply.get("revision") == revision)


def _build_observation_from_uia(
    hwnd: int,
    title: str,
    x0: int,
    y0: int,
    w0: int,
    h0: int,
    ad: AdapterBundle,
    gate: GateService,
    max_elements: int = 80,
    timeout_s: float = 2.0,
    actionable_only: bool = False,
) -> Observation:
    pid, pstart = ad.win32.get_window_pid_and_start(hwnd)
    pname = ad.win32.get_window_process_name(pid)
    client_rect = ad.win32.get_client_rect_screen(hwnd)
    dpi = ad.win32.get_dpi_for_hwnd(hwnd)
    rev = _next_obs_rev()
    now_mono = ad.clock.monotonic()
    deadline = now_mono + max(0.4, min(float(timeout_s), 6.0))

    elements: list[Element] = []
    seen: set[tuple[int, int, str]] = set()
    truncated = False

    native = _native_elements(ad, hwnd, pid, (x0, y0, w0, h0), rev, max_elements, actionable_only, timeout_s)
    stamp = None
    try:
        queue = []
        if native:
            elements, truncated, stamp = native
        else:
            from pywinauto import Desktop
            root = Desktop(backend="uia").window(handle=hwnd)
            queue = [(root.wrapper_object(), 0, "")]
        while queue and len(elements) < max_elements:
            if ad.clock.monotonic() >= deadline:
                truncated = True
                break
            ctrl, depth, parent_label = queue.pop(0)
            if depth > 7:
                continue
            try:
                children = ctrl.children()
            except Exception:
                continue
            for ch in children:
                if ad.clock.monotonic() >= deadline:
                    truncated = True
                    break
                if len(elements) >= max_elements:
                    truncated = True
                    break
                try:
                    info = ch.element_info
                    if info.element.CurrentIsPassword:
                        continue
                    ctype = info.control_type or ""
                    name = (info.name or "").strip().replace("\n", " ")[:60]
                    rect = info.rectangle
                    rw, rh = rect.width(), rect.height()
                    if rw < 6 or rh < 6:
                        continue
                    if rect.right < x0 or rect.left > x0 + w0 or rect.bottom < y0 or rect.top > y0 + h0:
                        continue
                    cx, cy = int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)
                    enabled = bool(getattr(info, "enabled", True))
                    rid = None
                    try:
                        raw_rid = getattr(info, "runtime_id", None)
                        if raw_rid:
                            rid = ".".join(str(v) for v in raw_rid)
                    except Exception:
                        pass
                    is_act = ctype in _ACTIONABLE_TYPES
                    if is_act or (not actionable_only and name and rw <= 600 and rh <= 120):
                        sig = (cx // 8, cy // 8, name[:25].lower())
                        if name and sig not in seen:
                            seen.add(sig)
                            elements.append(
                                Element(
                                    local_id=len(elements) + 1,
                                    role=ctype,
                                    short_name=name,
                                    bounds_px=(int(rect.left), int(rect.top), int(rw), int(rh)),
                                    enabled=enabled,
                                    visible=True,
                                    source="uia",
                                    confidence=1.0,
                                    runtime_id=rid,
                                    parent_group=parent_label[:24],
                                    clickable=is_act,
                                    revision=rev,
                                )
                            )
                    if depth < 7:
                        next_parent = name[:24] if ctype in ("Group", "ToolBar", "Pane", "Tab", "Menu") and name else parent_label
                        queue.append((ch, depth + 1, next_parent))
                except Exception:
                    continue
    except Exception:
        truncated = True

    mons = get_monitors_safe(ad)
    mon = find_monitor_for_rect(client_rect, mons)
    obs = Observation(
        session_id=gate.session_id,
        snapshot_id=uuid.uuid4().hex[:10],
        revision=rev,
        captured_monotonic=now_mono,
        hwnd=hwnd,
        process_id=pid,
        process_start=pstart,
        window_title=title[:60],
        process_name=pname,
        client_rect_px=client_rect,
        monitor=mon.index if mon is not None else 0,
        dpi=dpi,
        elements=elements,
        source="uia",
        truncated=truncated,
        expires_at=now_mono + DEFAULT_SNAPSHOT_TTL_S,
        monitor_rect_px=mon.rect_px if mon is not None else None,
        is_elevated=is_window_elevated_safe(ad, hwnd),
        native_stamp=stamp,
    )
    store_observation(obs)
    return obs


def inspect_screen_map(
    window_title: str | None = None,
    max_elements: int = 80,
    timeout_s: float = 2.0,
    actionable_only: bool = False,
    compact: bool = True,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
    fresh: bool = False,
) -> dict[str, Any]:
    """Extract a coordinate-indexed UIA map of a validated window (NEVER silently falls back to desktop)."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    ok, target = _resolve_target_strict(window_title, None, ad)
    if not ok:
        return {"ok": False, **target}

    # Bounded 1.5s UIA cache per (session, hwnd, rect, dpi, actionable_only) — cuts repeated UIA tree walks!
    hwnd = target["hwnd"]
    crect = ad.win32.get_client_rect_screen(hwnd)
    dpi = ad.win32.get_dpi_for_hwnd(hwnd)
    identity = ad.win32.get_window_pid_and_start(hwnd)
    ukey = (g.session_id, hwnd, identity, target["title"], crect, dpi, bool(actionable_only), int(max_elements))
    now_m = ad.clock.monotonic()
    obs: Observation | None = None
    cache_hit = False
    with _OBS_LOCK:
        cached_entry = _UIA_CACHE.get(ukey)
        if not fresh and cached_entry and now_m <= cached_entry[0] and native_current(cached_entry[1]):
            obs = cached_entry[1]
            cache_hit = True

    if obs is None:
        obs = _build_observation_from_uia(
            hwnd=hwnd,
            title=target["title"],
            x0=target["x"],
            y0=target["y"],
            w0=target["w"],
            h0=target["h"],
            ad=ad,
            gate=g,
            max_elements=max(10, min(int(max_elements), 400)),
            timeout_s=timeout_s,
            actionable_only=actionable_only,
        )
        with _OBS_LOCK:
            _UIA_CACHE[ukey] = (now_m + _UIA_CACHE_TTL_S, obs)
            while len(_UIA_CACHE) > 8:
                _UIA_CACHE.pop(next(iter(_UIA_CACHE)), None)

    if g.get_effective_pause()[0]:
        clear_vision_caches()
        return {"ok": False, "blocked": True, "code": "PAUSED"}
    if (ad.win32.get_window_pid_and_start(hwnd) != identity or
            (not window_title and ad.win32.get_foreground_hwnd() != hwnd) or
            is_protected_window_title(ad.win32.get_window_title(hwnd))):
        return {"ok": False, "code": "TARGET_CHANGED"}
    if compact:
        return {"ok": True, "code": ErrorCode.OK.value, "cache_hit": cache_hit, **obs.to_compact(), "count": len(obs.elements)}
    return {
        "ok": True,
        "code": ErrorCode.OK.value,
        "cache_hit": cache_hit,
        "snapshot_id": obs.snapshot_id,
        "engine": "dotnet" if obs.native_stamp else "python",
        "revision": obs.revision,
        "window": obs.window_title,
        "rect": {"x": target["x"], "y": target["y"], "w": target["w"], "h": target["h"]},
        "count": len(obs.elements),
        "truncated": obs.truncated,
        "elements": [e.to_legacy() for e in obs.elements],
    }


def ocr_image_file(
    image_path: str | Path,
    offset_x: int = 0,
    offset_y: int = 0,
    lang: str | None = None,
) -> dict[str, Any]:
    """Run zero-cloud Windows.Media.Ocr on an image file with explicit language verification."""
    ok_lang, lang_tag, lang_code = resolve_ocr_lang(lang)
    if not ok_lang:
        return {"ok": False, "code": lang_code, "available_languages": get_available_ocr_languages(), "lines": []}

    img_p = str(Path(image_path).resolve())
    with tempfile.TemporaryDirectory(prefix="pcbrain_ocr_") as td:
        script_path = Path(td) / "ocr.ps1"
        script_path.write_text(_WIN_OCR_PS, encoding="utf-8")
        argv = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path), "-ImgPath", img_p]
        if lang_tag:
            argv.extend(["-LangTag", lang_tag])
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12.0,
                creationflags=_NO_WIN,
            )
            if proc.returncode != 0:
                return {"ok": False, "code": ErrorCode.OCR_UNAVAILABLE.value, "detail": (proc.stderr or proc.stdout).strip()[:200], "lines": []}
            raw = proc.stdout.strip()
            if not raw:
                return {"ok": True, "code": ErrorCode.OK.value, "lines": [], "count": 0}
            data = json.loads(raw)
            if not data.get("ok", True):
                return {"ok": False, "code": data.get("code", ErrorCode.OCR_UNAVAILABLE.value), "lines": []}
            lines = []
            for ln in data.get("lines", []):
                lx = int(ln["x"]) + int(offset_x)
                ly = int(ln["y"]) + int(offset_y)
                lw, lh = int(ln["w"]), int(ln["h"])
                words = [
                    {
                        "text": w["t"],
                        "x": int(w["x"]) + int(offset_x),
                        "y": int(w["y"]) + int(offset_y),
                        "w": int(w["w"]),
                        "h": int(w["h"]),
                        "cx": int(w["x"]) + int(offset_x) + int(w["w"]) // 2,
                        "cy": int(w["y"]) + int(offset_y) + int(w["h"]) // 2,
                    }
                    for w in ln.get("words", [])
                ]
                lines.append(
                    {
                        "text": ln["text"],
                        "x": lx,
                        "y": ly,
                        "w": lw,
                        "h": lh,
                        "cx": lx + lw // 2,
                        "cy": ly + lh // 2,
                        "words": words,
                    }
                )
            return {"ok": True, "code": ErrorCode.OK.value, "engine": "windows_media_ocr", "lang": data.get("lang"), "count": len(lines), "lines": lines}
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": ErrorCode.TIMEOUT.value, "lines": []}
        except Exception as exc:
            return {"ok": False, "code": ErrorCode.OCR_UNAVAILABLE.value, "detail": str(exc)[:180], "lines": []}


def _ocr_pil_image(img: Image.Image, offset_x: int = 0, offset_y: int = 0, lang: str | None = None) -> dict[str, Any]:
    """Run OCR using an immediately-deleted private temp directory (zero persistent screenshots)."""
    ok_lang, _tag, lang_code = resolve_ocr_lang(lang)
    if not ok_lang:
        return {"ok": False, "code": lang_code, "available_languages": get_available_ocr_languages(), "lines": []}
    with tempfile.TemporaryDirectory(prefix="pcbrain_img_") as td:
        tmp_png = Path(td) / "frame.png"
        img.save(str(tmp_png), "PNG")
        return ocr_image_file(tmp_png, offset_x=offset_x, offset_y=offset_y, lang=lang)


def ocr_screen(
    window_title: str | None = None,
    region: list[int] | None = None,
    include_words: bool = False,
    lang: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Memory-only default OCR over a validated target window or region (zero persistent PNG files)."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    ok_lang, _tag, lang_code = resolve_ocr_lang(lang)
    if not ok_lang:
        return {"ok": False, "code": lang_code, "available_languages": get_available_ocr_languages(), "lines": []}

    ok, target = _resolve_target_strict(window_title, region, ad)
    if not ok:
        return {"ok": False, **target}

    img = ad.capture.grab_rgb(target["x"], target["y"], target["w"], target["h"])
    res = _ocr_pil_image(img, offset_x=target["x"], offset_y=target["y"], lang=lang)
    res["rect"] = [target["x"], target["y"], target["w"], target["h"]]
    if not include_words and res.get("lines"):
        for ln in res["lines"]:
            ln.pop("words", None)
    return res


def _save_debug_image_bounded(img: Image.Image, output_path: str | None = None) -> tuple[bool, str | None, str]:
    dbg_dir = get_screenshot_dir()
    dbg_dir.mkdir(parents=True, exist_ok=True)
    if output_path:
        ok_p, out, reason = resolve_safe_path(output_path, allowed_roots=[dbg_dir], must_exist=False)
        if not ok_p or out is None:
            return False, None, f"debug_save_denied:{reason}"
        if out.exists():
            return False, None, "debug_save_refusing_overwrite"
    else:
        out = dbg_dir / f"som_{int(time.time()*1000)}.png"
    img.save(str(out), "PNG")
    files = sorted(dbg_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[MAX_DEBUG_RETENTION:]:
        try:
            old.unlink()
        except OSError:
            pass
    return True, str(out), "ok"


def capture_screen_som(
    window_title: str | None = None,
    region: list[int] | None = None,
    max_elements: int = 60,
    include_ocr: str = "auto",
    lang: str | None = None,
    debug_save: bool = False,
    output_path: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Set-of-Mark observation (memory-only by default; writes PNG ONLY when debug_save=True)."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    ok, target = _resolve_target_strict(window_title, region, ad)
    if not ok:
        return {"ok": False, **target}

    max_el = max(10, min(int(max_elements), 150))
    x0, y0, w0, h0 = target["x"], target["y"], target["w"], target["h"]
    hwnd = target["hwnd"]
    img = ad.capture.grab_rgb(x0, y0, w0, h0)

    uia_obs: Observation | None = None
    uia_els: list[Element] = []
    if not region and hwnd:
        uia_obs = _build_observation_from_uia(hwnd, target["title"], x0, y0, w0, h0, ad, g, max_elements=max_el, timeout_s=2.0, actionable_only=True)
        uia_els = uia_obs.elements

    rev = uia_obs.revision if uia_obs else _next_obs_rev()
    mode = include_ocr.strip().lower()
    use_ocr = mode == "always" or (mode == "auto" and len(uia_els) < 10)
    ocr_lines: list[dict[str, Any]] = []
    ocr_status: str | None = None
    if use_ocr and len(uia_els) < max_el:
        ocr_res = _ocr_pil_image(img, offset_x=x0, offset_y=y0, lang=lang)
        if ocr_res.get("ok"):
            ocr_lines = ocr_res.get("lines", [])
        else:
            ocr_status = ocr_res.get("code", ErrorCode.OCR_UNAVAILABLE.value)

    elements = merge_uia_and_ocr_elements(uia_els, ocr_lines, max_elements=max_el, revision=rev)
    pid, pstart = ad.win32.get_window_pid_and_start(hwnd) if hwnd else (0, 0.0)
    crect = ad.win32.get_client_rect_screen(hwnd) if hwnd else (x0, y0, w0, h0)
    mon = find_monitor_for_rect(crect, get_monitors_safe(ad))
    now_mono = ad.clock.monotonic()
    obs = Observation(
        session_id=g.session_id,
        snapshot_id=uuid.uuid4().hex[:10],
        revision=rev,
        captured_monotonic=now_mono,
        hwnd=hwnd,
        process_id=pid,
        process_start=pstart,
        window_title=target["title"][:60],
        process_name=ad.win32.get_window_process_name(pid) if pid else "",
        client_rect_px=crect,
        monitor=mon.index if mon is not None else 0,
        dpi=ad.win32.get_dpi_for_hwnd(hwnd) if hwnd else 96,
        elements=elements,
        source="merged" if (uia_els and ocr_lines) else ("ocr" if ocr_lines else "uia"),
        truncated=(uia_obs.truncated if uia_obs else False) or len(elements) >= max_el,
        expires_at=now_mono + DEFAULT_SNAPSHOT_TTL_S,
        monitor_rect_px=mon.rect_px if mon is not None else None,
        is_elevated=is_window_elevated_safe(ad, hwnd) if hwnd else False,
    )
    store_observation(obs)

    saved_path: str | None = None
    if debug_save:
        draw = ImageDraw.Draw(img, "RGBA")
        try:
            font = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 14)
        except Exception:
            font = ImageFont.load_default()
        for el in elements:
            rx1 = max(0, el.bounds_px[0] - x0)
            ry1 = max(0, el.bounds_px[1] - y0)
            rx2 = min(w0 - 1, el.bounds_px[0] + el.bounds_px[2] - x0)
            ry2 = min(h0 - 1, el.bounds_px[1] + el.bounds_px[3] - y0)
            color = (14, 165, 233, 220) if el.source in ("uia", "merged") else (245, 158, 11, 220)
            draw.rectangle([rx1, ry1, rx2, ry2], outline=color, width=2)
            label = str(el.local_id)
            bx, by = max(0, rx1), max(0, ry1 - 18) if ry1 >= 18 else ry1
            draw.rectangle([bx, by, bx + 10 + 8 * len(label), by + 17], fill=(15, 23, 42, 235), outline=color, width=1)
            draw.text((bx + 4, by + 1), label, fill=(255, 255, 255, 255), font=font)
        ok_dbg, saved_path, dbg_reason = _save_debug_image_bounded(img, output_path=output_path)
        if not ok_dbg:
            return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": dbg_reason}

    out: dict[str, Any] = {
        "ok": True,
        "code": ErrorCode.OK.value,
        "memory_only": not debug_save,
        "image_path": saved_path,
        "ocr_used": bool(use_ocr),
        "ocr_status": ocr_status,
        "count": len(elements),
        **obs.to_compact(),
    }
    return out


def _match_score(query: str, text: str) -> float:
    q = query.strip().lower()
    t = text.strip().lower()
    if not q or not t:
        return 0.0
    if q == t:
        return 1.0
    if q in t:
        return 0.85 + 0.1 * (len(q) / max(len(t), 1))
    qt, tt = set(q.split()), set(t.split())
    ov = len(qt & tt)
    return (0.5 + 0.3 * (ov / len(qt))) if ov else 0.0


def find_on_screen(
    query: str,
    window_title: str | None = None,
    method: str = "auto",
    lang: str | None = None,
    max_results: int = 8,
    show_marker: bool = False,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Find a button, label, or text via UIA first then local OCR; flags AMBIGUOUS duplicate labels."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    m = method.strip().lower()
    if m == "auto":
        hwnd = ad.win32.find_hwnd_by_title(window_title) if window_title else ad.win32.get_foreground_hwnd()
        if browser_window(ad, hwnd):
            m = "uia"
    hits: list[dict[str, Any]] = []
    if m in ("auto", "uia"):
        uia = inspect_screen_map(window_title=window_title, max_elements=400, timeout_s=2.0, compact=False, adapters=ad, gate=g)
        if not uia.get("ok"):
            return uia
        for el in uia.get("elements", []):
            sc = _match_score(query, el["name"])
            if sc > 0:
                hits.append({**el, "score": round(sc, 3)})

    if m == "ocr" or (m == "auto" and not any(h["score"] >= 0.8 for h in hits)):
        ocr = ocr_screen(window_title=window_title, include_words=True, lang=lang, adapters=ad, gate=g)
        if not ocr.get("ok"):
            if not hits:
                return ocr
        else:
            for ln in ocr.get("lines", []):
                sc = _match_score(query, ln["text"])
                if sc > 0:
                    hits.append({"name": ln["text"], "type": "OCRLine", "source": "ocr", "x": ln["x"], "y": ln["y"], "w": ln["w"], "h": ln["h"], "cx": ln["cx"], "cy": ln["cy"], "score": round(sc, 3)})

    hits.sort(key=lambda h: (h["score"], 1 if h["source"] == "uia" else 0), reverse=True)
    deduped: list[dict[str, Any]] = []
    for h in hits:
        if any(abs(h["cx"] - d["cx"]) < 14 and abs(h["cy"] - d["cy"]) < 10 for d in deduped):
            continue
        deduped.append(h)
        if len(deduped) >= max_results:
            break

    ambiguous = len(deduped) >= 2 and abs(deduped[0]["score"] - deduped[1]["score"]) < 0.01 and deduped[0]["score"] >= 0.85
    overlay_marked = False
    if (show_marker and deduped and not ambiguous and deduped[0]["score"] >= 0.8
            and not g.get_effective_pause()[0]):
        top = deduped[0]
        cur_x, cur_y = ad.win32.get_cursor_pos()
        mres = show_target_marker(
            x=top["x"],
            y=top["y"],
            width=top.get("w"),
            height=top.get("h"),
            from_xy=(cur_x, cur_y),
            label="Found" if m == "uia" else f"Found: {str(top.get('name') or query)[:40]}",
            kind="box",
            color="#F59E0B" if ambiguous else "#38BDF8",
            duration_ms=2600,
        )
        overlay_marked = bool(mres.get("overlay_marked"))
    return {
        "ok": True,
        "action_status": ActionStatus.TARGET_FOUND.value if deduped else ActionStatus.BLOCKED.value,
        "code": ErrorCode.AMBIGUOUS.value if ambiguous else (ErrorCode.OK.value if deduped else ErrorCode.NOT_FOUND.value),
        "ambiguous": ambiguous,
        "overlay_marked": overlay_marked,
        "count": len(deduped),
        "matches": deduped,
    }


def _tile_hashes(arr: np.ndarray, grid: tuple[int, int] = (8, 6)) -> list[str]:
    """Compute coarse tile hashes to ignore tiny cursor-blink / clock noise."""
    h, w, _ = arr.shape
    gx, gy = grid
    th, tw = max(1, h // gy), max(1, w // gx)
    # Quantize pixels (step 16) so tiny compression/anti-aliasing flicker doesn't flip hashes
    quant = (arr // 16).astype(np.uint8)
    hashes: list[str] = []
    for r in range(gy):
        for c in range(gx):
            tile = quant[r * th : (r + 1) * th, c * tw : (c + 1) * tw]
            hashes.append(hashlib.blake2b(tile.tobytes(), digest_size=4).hexdigest())
    return hashes


def screen_diff(
    window_title: str | None = None,
    region: list[int] | None = None,
    save_baseline: bool = True,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """In-memory tile-hash screen diff restricted to target window/region (zero disk PNG writes)."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    ok, target = _resolve_target_strict(window_title, region, ad)
    if not ok:
        return {"ok": False, **target}

    key = f"{target['hwnd']}:{target['x']},{target['y']},{target['w']},{target['h']}"
    img = ad.capture.grab_rgb(target["x"], target["y"], target["w"], target["h"]).resize((256, 144))
    arr = np.asarray(img, dtype=np.uint8)
    cur_hashes = _tile_hashes(arr)

    with _BASELINE_LOCK:
        prev_arr = _BASELINES.get(key)
        had_baseline = prev_arr is not None
        mean_diff = 0.0
        changed_tiles = 0
        if prev_arr is not None:
            mean_diff = float(np.abs(arr.astype(np.float32) - prev_arr.astype(np.float32)).mean())
            prev_hashes = _tile_hashes(prev_arr)
            changed_tiles = sum(1 for a, b in zip(cur_hashes, prev_hashes) if a != b)
        if save_baseline:
            if len(_BASELINES) > 16:
                _BASELINES.pop(next(iter(_BASELINES)))
            _BASELINES[key] = arr

    return {
        "ok": True,
        "code": ErrorCode.OK.value,
        "had_baseline": had_baseline,
        "mean_abs_diff": round(mean_diff, 3),
        "changed_tiles": changed_tiles,
        "total_tiles": len(cur_hashes),
        # Require >=2 changed tiles so a single blinking cursor/clock tile doesn't trigger false refreshes
        "changed": had_baseline and (changed_tiles >= 2 or mean_diff >= 2.0),
    }


def wait_for_text(
    query: str,
    timeout_s: float = 10.0,
    poll_s: float = 0.5,
    window_title: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Bounded polling until text/element appears or stop token triggers."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    start = ad.clock.monotonic()
    deadline = start + max(0.3, min(float(timeout_s), 30.0))
    while True:
        if g.stop_token.is_stopped:
            return {"ok": False, "blocked": True, "code": ErrorCode.CANCELLED.value, "found": False}
        res = find_on_screen(query, window_title=window_title, method="auto", max_results=3, adapters=ad, gate=g)
        if res.get("blocked"):
            return res
        if res.get("ok") and res.get("count", 0) > 0:
            return {"ok": True, "code": ErrorCode.OK.value, "found": True, "elapsed_s": round(ad.clock.monotonic() - start, 2), "matches": res["matches"]}
        if ad.clock.monotonic() >= deadline:
            return {"ok": True, "code": ErrorCode.TIMEOUT.value, "found": False, "elapsed_s": round(ad.clock.monotonic() - start, 2), "matches": []}
        ad.clock.sleep(max(0.15, min(float(poll_s), 2.5)))
