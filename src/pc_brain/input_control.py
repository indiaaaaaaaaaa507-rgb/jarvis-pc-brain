"""Guarded DPI-aware Win32 SendInput control with:
- Human-like eased mouse motion modes (fast / balanced / deliberate)
- Smooth click, drag, draw, and stepped scroll with guaranteed reverse-order release
- Elevated-window (UIPI) & Skydive self-approval protection
- Tight physical-input yield (cursor drift + unexpected buttons/modifiers/Esc)
- Keyboard focus lock, UTF-16 Unicode pacing/normalization, and post-action verification
- Intelligent UIA-first `smart_scroll` with end-of-content detection (pixel diff fallback only)
- Closed-loop phased verification & non-destructive Skydive overlay target markers
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import math
import os
import time
from typing import Any, Callable

from .adapters import (
    AdapterBundle,
    InputAdapter,
    browser_window,
    default_adapters,
    get_async_keys_safe,
    get_focused_element_safe,
    get_monitors_safe,
    get_scroll_state_safe,
    is_window_elevated_safe,
)
from .config import enable_dpi_awareness, get_skydive_state_path, is_protected_window_title
from .coords import (
    clamp_to_rect,
    find_monitor_for_point,
    physical_to_normalized,
    rect_changed,
    rect_contains,
)
from .gate import GateService, get_gate
from .models import ActionStatus, ErrorCode, TaskState
from .overlay_bridge import show_input_activity, show_target_marker
from .screen_vision import get_observation
from . import security_guard

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

ULONG_PTR = ctypes.c_size_t

_BUTTON_TO_VK = {
    MOUSEEVENTF_LEFTUP: 0x01,
    MOUSEEVENTF_RIGHTUP: 0x02,
    MOUSEEVENTF_MIDDLEUP: 0x04,
}
_MONITORED_PHYSICAL_VKS = (0x01, 0x02, 0x04, 0x10, 0x11, 0x12, 0x5B, 0x5C, 0x1B)

MOTION_PROFILES: dict[str, dict[str, Any]] = {
    "fast": {
        "min_steps": 4,
        "max_steps": 10,
        "px_per_step": 95,
        "duration_ms": 85,
        "curve": 0.04,
        "click_hold_ms": 18,
        "dbl_gap_ms": 40,
        "key_hold_ms": 8,
        "type_pacing_ms": 4,
        "scroll_chunk": 120,
        "scroll_gap_ms": 20,
    },
    "balanced": {
        "min_steps": 8,
        "max_steps": 22,
        "px_per_step": 48,
        "duration_ms": 190,
        "curve": 0.08,
        "click_hold_ms": 30,
        "dbl_gap_ms": 55,
        "key_hold_ms": 14,
        "type_pacing_ms": 12,
        "scroll_chunk": 120,
        "scroll_gap_ms": 40,
    },
    "deliberate": {
        "min_steps": 14,
        "max_steps": 36,
        "px_per_step": 28,
        "duration_ms": 360,
        "curve": 0.11,
        "click_hold_ms": 50,
        "dbl_gap_ms": 75,
        "key_hold_ms": 22,
        "type_pacing_ms": 26,
        "scroll_chunk": 120,
        "scroll_gap_ms": 70,
    },
}


def resolve_motion_mode(mode: str | None) -> tuple[str, dict[str, Any]]:
    key = (mode or "balanced").strip().lower()
    if key not in MOTION_PROFILES:
        key = "balanced"
    return key, MOTION_PROFILES[key]


def _min_jerk(t: float) -> float:
    u = max(0.0, min(1.0, t))
    return u * u * u * (10.0 - 15.0 * u + 6.0 * u * u)


def build_motion_path(
    sx: int,
    sy: int,
    tx: int,
    ty: int,
    *,
    mode: str = "balanced",
    steps_override: int | None = None,
    bounds: tuple[int, int, int, int] | None = None,
    curved: bool = True,
    target_size: int | None = None,
) -> list[tuple[int, int]]:
    """Generate a smooth minimum-jerk human-like cursor path ending at exact (tx, ty)."""
    _, prof = resolve_motion_mode(mode)
    dx = tx - sx
    dy = ty - sy
    dist = math.hypot(dx, dy)
    if dist < 2.0:
        return [(int(tx), int(ty))]

    if steps_override is not None and steps_override >= 2:
        n_steps = max(2, min(int(steps_override), 100))
    else:
        est = int(round(dist / max(1, prof["px_per_step"])))
        n_steps = max(int(prof["min_steps"]), min(int(prof["max_steps"]), est))

    arc = 0.0
    nx, ny = 0.0, 0.0
    if curved and dist >= 24.0:
        # Deterministic slight perpendicular bow so paths feel smooth without randomness flakes.
        sign = 1.0 if ((sx + sy + tx + ty) % 2 == 0) else -1.0
        arc = sign * min(12.0, max(1, target_size or 36) / 3, dist * float(prof["curve"]))
        nx, ny = -dy / dist, dx / dist

    pts: list[tuple[int, int]] = []
    for i in range(1, n_steps + 1):
        t = i / n_steps
        s = _min_jerk(t)
        bow = 4.0 * s * (1.0 - s) * arc
        px = sx + dx * s + nx * bow
        py = sy + dy * s + ny * bow
        if i == n_steps:
            ix, iy = int(tx), int(ty)
        elif bounds is not None:
            ix, iy = clamp_to_rect(px, py, bounds)
        else:
            ix, iy = int(round(px)), int(round(py))
        # Stay within the segment's bounding box, including on negative monitors.
        ix = max(min(sx, tx), min(max(sx, tx), ix))
        iy = max(min(sy, ty), min(max(sy, ty), iy))
        if not pts or pts[-1] != (ix, iy):
            pts.append((ix, iy))
    if pts[-1] != (int(tx), int(ty)):
        pts.append((int(tx), int(ty)))
    return pts


def _user32():
    return ctypes.windll.user32 if os.name == "nt" else None


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]


def _norm_abs(x: int, y: int, virtual_desktop: tuple[int, int, int, int]) -> tuple[int, int]:
    return physical_to_normalized(x, y, virtual_desktop)


class RealSendInputAdapter:
    def __init__(self, ad: AdapterBundle) -> None:
        self._ad = ad

    def send_mouse_raw(self, flags: int, x: int | None = None, y: int | None = None, data: int = 0) -> int:
        enable_dpi_awareness()
        dx, dy = 0, 0
        if x is not None and y is not None:
            dx, dy = _norm_abs(int(x), int(y), self._ad.win32.get_virtual_desktop())
            flags |= MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
        inp = INPUT(type=INPUT_MOUSE, mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0))
        return int(_user32().SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))

    def send_vk(self, vk: int, keyup: bool = False) -> int:
        inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP if keyup else 0, time=0, dwExtraInfo=0))
        return int(_user32().SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT)))

    def send_unicode_char(self, ch: str) -> int:
        # Win32 Unicode events carry UTF-16 code units, including surrogate pairs.
        if ch == "\n":
            units, is_vk = [0x0D], True
        elif ch == "\t":
            units, is_vk = [0x09], True
        else:
            units, is_vk = list(memoryview(ch.encode("utf-16-le")).cast("H")), False
        events = []
        for unit in units:
            for release in (0, KEYEVENTF_KEYUP):
                vk, scan, flags = (unit, 0, release) if is_vk else (0, unit, KEYEVENTF_UNICODE | release)
                events.append(INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags)))
        batch = (INPUT * len(events))(*events)
        sent = _user32().SendInput(len(events), batch, ctypes.sizeof(INPUT))
        return int(sent) if sent == len(events) else 0


def _input_of(ad: AdapterBundle, hwnd: int) -> InputAdapter:
    if ad.input_backend is not None:
        return ad.input_backend
    from .windows_engine import NativeInput, actuator
    from .adapters import RealWin32Adapter
    fallback = RealSendInputAdapter(ad)
    if isinstance(ad.win32, RealWin32Adapter) and actuator.ready():
        return NativeInput(hwnd, fallback)
    return fallback


def _button_flags(button: str) -> tuple[int, int]:
    b = (button or "left").strip().lower()
    if b == "right":
        return MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    if b == "middle":
        return MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
    return MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP


def _is_skydive_overlay_hwnd(hwnd: int, ad: AdapterBundle) -> bool:
    """Prevent PC-Brain from clicking/typing into Skydive's own ConfirmDialog or HUD pill."""
    if not hwnd:
        return False
    try:
        path = get_skydive_state_path()
        if not path.exists():
            return False
        data = json.loads(path.read_text(encoding="utf-8"))
        wpid = int(data.get("watcher_pid") or 0)
        if wpid <= 0:
            return False
        pid, _ = ad.win32.get_window_pid_and_start(hwnd)
        return pid == wpid
    except Exception:
        return False


def _target_window_guard(hwnd: int, ad: AdapterBundle) -> tuple[bool, str, str, str]:
    """Check protected titles, elevated UIPI windows, and Skydive self-approval protection."""
    if not hwnd:
        return True, ErrorCode.OK.value, ActionStatus.TARGET_FOUND.value, ""
    if _is_skydive_overlay_hwnd(hwnd, ad):
        return False, ErrorCode.PERMISSION_REQUIRED.value, ActionStatus.BLOCKED.value, "skydive_overlay_protected"
    if is_protected_window_title(ad.win32.get_window_title(hwnd)):
        return False, ErrorCode.PROTECTED_TARGET.value, ActionStatus.BLOCKED.value, "protected_window"
    if is_window_elevated_safe(ad, hwnd):
        return False, ErrorCode.ELEVATED_TARGET.value, ActionStatus.PERMISSION_REQUIRED.value, "elevated_window_protected"
    return True, ErrorCode.OK.value, ActionStatus.TARGET_FOUND.value, ""


def _snapshot_baseline_down_vks(ad: AdapterBundle) -> set[int]:
    states = get_async_keys_safe(ad, _MONITORED_PHYSICAL_VKS)
    return {vk for vk, down in states.items() if down}


def _check_mid_action(
    g: GateService,
    ad: AdapterBundle,
    expected_hwnd: int,
    deadline_mono: float | None = None,
    check_takeover: bool = False,
    check_password: bool = False,
    held_vks: set[int] | None = None,
    baseline_down_vks: set[int] | None = None,
    takeover_tolerance_px: int = 45,
) -> tuple[bool, str, str]:
    paused, reason, _ = g.get_effective_pause()
    if paused:
        return False, ErrorCode.PAUSED.value, reason
    if deadline_mono is not None and ad.clock.monotonic() > deadline_mono:
        return False, ErrorCode.TIMEOUT.value, "action_deadline_exceeded"
    if expected_hwnd and ad.win32.get_foreground_hwnd() != expected_hwnd:
        return False, ErrorCode.TARGET_CHANGED.value, "foreground_focus_lost"
    if check_takeover:
        key_states = get_async_keys_safe(ad, _MONITORED_PHYSICAL_VKS)
        hit, phys_reason = g.check_physical_input(
            ad.win32.get_cursor_pos(),
            tolerance_px=takeover_tolerance_px,
            key_states=key_states,
            held_vks=held_vks,
            baseline_down_vks=baseline_down_vks,
        )
        if hit:
            return False, ErrorCode.PAUSED.value, f"user_takeover_detected:{phys_reason}"
    if check_password and ad.win32.is_focused_password_field():
        return False, ErrorCode.PROTECTED_TARGET.value, "password_field_focused"
    return True, ErrorCode.OK.value, ""


def _status_for_failure(code: str, reason: str) -> str:
    if "user_takeover" in reason or code == ErrorCode.PHYSICAL_INPUT.value:
        return ActionStatus.PHYSICAL_INPUT.value
    if code == ErrorCode.FOCUS_CHANGED.value or "focus_lost" in reason or "foreground_hwnd" in reason:
        return ActionStatus.FOCUS_CHANGED.value
    if code == ErrorCode.STALE_VIEW.value or "expired" in reason or "dpi_changed" in reason or "window_moved" in reason:
        return ActionStatus.STALE_CONTEXT.value
    if code in (ErrorCode.PERMISSION_REQUIRED.value, ErrorCode.ELEVATED_TARGET.value):
        return ActionStatus.PERMISSION_REQUIRED.value
    return ActionStatus.BLOCKED.value


def _emit_guarded_mouse(
    inp: InputAdapter,
    g: GateService,
    ad: AdapterBundle,
    expected_hwnd: int,
    flags: int,
    x: int | None = None,
    y: int | None = None,
    data: int = 0,
    deadline_mono: float | None = None,
    check_takeover: bool = False,
    held_vks: set[int] | None = None,
    baseline_down_vks: set[int] | None = None,
) -> tuple[bool, str, str]:
    """Central R01 dispatch: checks stop, pause, deadline, focus & physical takeover IMMEDIATELY before every event."""
    ok, code, reason = _check_mid_action(
        g,
        ad,
        expected_hwnd,
        deadline_mono=deadline_mono,
        check_takeover=check_takeover,
        held_vks=held_vks,
        baseline_down_vks=baseline_down_vks,
    )
    if not ok:
        return False, code, reason
    rc = inp.send_mouse_raw(flags, x=x, y=y, data=data)
    if rc < 1:
        return False, ErrorCode.UNKNOWN_OUTCOME.value, "sendinput_rejected_or_uipi"
    if x is not None and y is not None:
        g.record_emitted_cursor(x, y)
    return True, ErrorCode.OK.value, ""


def _emit_guarded_vk(
    inp: InputAdapter,
    g: GateService,
    ad: AdapterBundle,
    expected_hwnd: int,
    vk: int,
    keyup: bool = False,
    deadline_mono: float | None = None,
    check_takeover: bool = False,
    held_vks: set[int] | None = None,
    baseline_down_vks: set[int] | None = None,
) -> tuple[bool, str, str]:
    if not keyup:
        ok, code, reason = _check_mid_action(
            g,
            ad,
            expected_hwnd,
            deadline_mono=deadline_mono,
            check_takeover=check_takeover,
            held_vks=held_vks,
            baseline_down_vks=baseline_down_vks,
        )
        if not ok:
            return False, code, reason
    rc = inp.send_vk(vk, keyup)
    if rc < 1:
        return False, ErrorCode.UNKNOWN_OUTCOME.value, "sendinput_vk_rejected"
    return True, ErrorCode.OK.value, ""


def _release_held_buttons(inp: InputAdapter, held_buttons: list[int]) -> tuple[bool, int]:
    errors = 0
    for uflag in reversed(list(held_buttons)):
        try:
            rc = inp.send_mouse_raw(uflag)
            if rc < 1:
                errors += 1
        except Exception:
            errors += 1
    held_buttons.clear()
    return errors == 0, errors


def _release_held_vks(inp: InputAdapter, held_vks: list[int]) -> tuple[bool, int]:
    errors = 0
    for vk in reversed(list(held_vks)):
        try:
            rc = inp.send_vk(vk, True)
            if rc < 1:
                errors += 1
        except Exception:
            errors += 1
    held_vks.clear()
    return errors == 0, errors


def _move_cursor_smooth(
    inp: InputAdapter,
    g: GateService,
    ad: AdapterBundle,
    expected_hwnd: int,
    tx: int,
    ty: int,
    *,
    mode: str = "balanced",
    steps_override: int | None = None,
    duration_ms: int | None = None,
    bounds: tuple[int, int, int, int] | None = None,
    deadline_mono: float | None = None,
    held_vks: set[int] | None = None,
    baseline_down_vks: set[int] | None = None,
    check_takeover: bool = True,
    curved: bool = True,
    target_size: int | None = None,
) -> tuple[bool, str, str, int]:
    sx, sy = ad.win32.get_cursor_pos()
    path = build_motion_path(sx, sy, tx, ty, mode=mode, steps_override=steps_override, bounds=bounds,
                             curved=curved, target_size=target_size)
    name, prof = resolve_motion_mode(mode)
    total_ms = int(prof["duration_ms"] if duration_ms is None else max(0, min(int(duration_ms), 2000)))
    if name == "fast" and duration_ms is None:
        total_ms = min(total_ms, 36 + int(math.hypot(tx - sx, ty - sy) / 20))
        if target_size:
            # Use target width as a conservative shortcut for large controls.
            difficulty = math.log2(1 + math.hypot(tx - sx, ty - sy) / max(1, target_size))
            total_ms = min(total_ms, round(22 + 10 * difficulty))
    # Pace against the start time so IPC/guard overhead does not accumulate per step.
    started = ad.clock.monotonic()
    interval = total_ms / 1000 / max(1, len(path) - 1)
    emitted = 0
    for px, py in path:
        ok, c, r = _emit_guarded_mouse(
            inp,
            g,
            ad,
            expected_hwnd,
            0,
            px,
            py,
            deadline_mono=deadline_mono,
            check_takeover=(check_takeover and emitted > 0),
            held_vks=held_vks,
            baseline_down_vks=baseline_down_vks,
        )
        if not ok:
            return False, c, r, emitted
        emitted += 1
        if interval and emitted < len(path):
            remaining = started + emitted * interval - ad.clock.monotonic()
            if remaining > 0:
                ad.clock.sleep(remaining)
    return True, ErrorCode.OK.value, "", emitted


def _guard_and_idem(op: str, dry_run: bool, g: GateService, request_id: str | None, payload: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if not dry_run and request_id:
        st, prev = g.check_idempotency(request_id, payload=payload)
        if st == "mismatch":
            return {"ok": False, "status": "error", "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "request_id_payload_mismatch"}
        if st == "duplicate":
            return {"ok": False, "status": "unknown", "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.UNKNOWN_OUTCOME.value, "duplicate_blocked": True, "previous": prev}
    dec = g.authorize(op, dry_run=dry_run)
    if not dec.allowed:
        return {
            "ok": False,
            "blocked": True,
            "status": "blocked",
            "action_status": ActionStatus.PERMISSION_REQUIRED.value if dec.code == ErrorCode.PERMISSION_REQUIRED else ActionStatus.BLOCKED.value,
            "code": dec.code.value,
            "reason": dec.reason,
            "requires_user": dec.requires_user,
        }
    return None


def _in_rect(x: int, y: int, rect: tuple[int, int, int, int]) -> bool:
    return rect_contains(rect, x, y)


def _monitor_meta(x: int, y: int, ad: AdapterBundle) -> dict[str, Any]:
    mons = get_monitors_safe(ad)
    mon = find_monitor_for_point(x, y, mons)
    if mon is None:
        return {"monitor": 0, "dpi": 96}
    return {"monitor": mon.index, "dpi": mon.dpi, "monitor_rect": list(mon.rect_px)}


def get_cursor_pos(adapters: AdapterBundle | None = None) -> dict[str, Any]:
    ad = adapters or default_adapters()
    x, y = ad.win32.get_cursor_pos()
    meta = _monitor_meta(int(x), int(y), ad)
    return {"x": int(x), "y": int(y), **meta}


def mouse_action(
    action: str,
    x: int | None = None,
    y: int | None = None,
    to_x: int | None = None,
    to_y: int | None = None,
    button: str = "left",
    delta: int = 0,
    steps: int | None = None,
    duration_ms: int | None = None,
    mode: str = "fast",
    show_marker: bool = True,
    marker_label: str = "",
    marker_bounds: tuple[int, int, int, int] | None = None,
    dry_run: bool = False,
    request_id: str | None = None,
    expected_hwnd: int | None = None,
    deadline_s: float = 5.0,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
    before_click: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ad = adapters or default_adapters()
    g = gate or get_gate()
    mode_name, prof = resolve_motion_mode(mode)
    act = (action or "").strip().lower()
    if act not in {"move", "click", "double_click", "right_click", "middle_click", "down", "up", "drag", "scroll", "hscroll"}:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": f"Unsupported action: {action}"}

    req_payload = {"action": act, "x": x, "y": y, "to_x": to_x, "to_y": to_y, "button": button, "delta": delta, "mode": mode_name}
    blocked = _guard_and_idem(act, dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked
    if act == "drag" and (to_x is None or to_y is None):
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "drag requires to_x and to_y"}

    phases: list[str] = ["observe"]
    fg = ad.win32.get_foreground_hwnd()
    target_hwnd = expected_hwnd if expected_hwnd is not None else fg
    cur_x, cur_y = ad.win32.get_cursor_pos()
    cx = cur_x if x is None else int(x)
    cy = cur_y if y is None else int(y)
    phases.append("locate")

    # Check virtual desktop AND authorized target client bounds (R04)
    vdesk = ad.win32.get_virtual_desktop()
    if not _in_rect(cx, cy, vdesk):
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "coordinates_outside_virtual_desktop", "phases": phases}
    crect: tuple[int, int, int, int] = (0, 0, 0, 0)
    if target_hwnd and ad.win32.is_window_valid(target_hwnd):
        crect = ad.win32.get_client_rect_screen(target_hwnd)
        if crect[2] > 0 and crect[3] > 0 and not _in_rect(cx, cy, crect):
            return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "coordinates_outside_target_client_bounds", "phases": phases}
        if act == "drag" and crect[2] > 0 and crect[3] > 0 and not _in_rect(int(to_x), int(to_y), crect):
            return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "drag_destination_outside_target_client_bounds", "phases": phases}
    if act == "drag" and not _in_rect(int(to_x), int(to_y), vdesk):
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "drag_destination_outside_virtual_desktop", "phases": phases}

    if dry_run:
        return {
            "ok": True,
            "status": "dry_run",
            "action_status": ActionStatus.TARGET_FOUND.value,
            "code": ErrorCode.DRY_RUN.value,
            "action": act,
            "mode": mode_name,
            "x": cx,
            "y": cy,
            "to": [int(to_x), int(to_y)] if to_x is not None and to_y is not None else None,
            "phases": phases,
            **_monitor_meta(cx, cy, ad),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    deadline_mono = ad.clock.monotonic() + max(0.2, float(deadline_s))
    overlay_marked = False
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.OWNER_BUSY.value, "reason": "single_writer_busy", "phases": phases}
        phases.append("safety_check")
        ok_pre, pcode, preason = _check_mid_action(g, ad, target_hwnd, deadline_mono=deadline_mono)
        if not ok_pre:
            return {"ok": False, "blocked": True, "action_status": _status_for_failure(pcode, preason), "code": pcode, "reason": preason, "requires_user": True, "phases": phases}
        ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(fg, ad)
        if not ok_tg:
            return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "reason": tg_reason, "requires_user": True, "phases": phases}

        if show_marker and act not in ("up",):
            bx, by, bw, bh = marker_bounds if marker_bounds is not None else (cx, cy, 0, 0)
            mres = show_target_marker(
                x=bx,
                y=by,
                width=bw if bw >= 4 else None,
                height=bh if bh >= 4 else None,
                from_xy=(cur_x, cur_y) if math.hypot(cx - cur_x, cy - cur_y) >= 48 else None,
                label=marker_label,
                kind="box" if bw >= 4 and bh >= 4 else "ring",
                show_ripple=(act in ("click", "double_click", "right_click", "middle_click")),
                duration_ms=750 if mode_name == "fast" else 1400,
                cursor_ms=max(650, (duration_ms or 0) + 500, 1100 if act == "drag" else 0),
            )
            overlay_marked = bool(mres.get("overlay_marked"))

        inp = _input_of(ad, target_hwnd)
        down_f, up_f = _button_flags(button)
        held_buttons: list[int] = []
        baseline_vks = _snapshot_baseline_down_vks(ad)
        released_all = True
        release_errors = 0
        move_steps_emitted = 0
        drag_steps_emitted = 0
        g.reset_cursor_baseline()
        if g.task.state == TaskState.AUTHORIZE:
            g.task.transition(TaskState.ACT, f"mouse:{act}")
        phases.append("act")

        def _held_vk_set() -> set[int]:
            return {_BUTTON_TO_VK[f] for f in held_buttons if f in _BUTTON_TO_VK}

        def _abort(code: str, reason: str, **extra: Any) -> dict[str, Any]:
            nonlocal released_all, release_errors
            if held_buttons:
                released_all, release_errors = _release_held_buttons(inp, held_buttons)
            is_blk = code in (
                ErrorCode.PAUSED.value,
                ErrorCode.TARGET_CHANGED.value,
                ErrorCode.TIMEOUT.value,
                ErrorCode.PROTECTED_TARGET.value,
                ErrorCode.ELEVATED_TARGET.value,
                ErrorCode.PHYSICAL_INPUT.value,
            )
            res = {
                "ok": False,
                "status": "blocked" if is_blk else "unknown",
                "action_status": _status_for_failure(code, reason),
                "code": code,
                "reason": reason,
                "failure_reason": reason,
                "released_all": released_all,
                "release_errors": release_errors,
                "overlay_marked": overlay_marked,
                "mode": mode_name,
                "phases": phases,
                **extra,
            }
            if is_blk:
                res["blocked"] = True
            return res

        def _approach(tx: int, ty: int) -> tuple[bool, str, str]:
            nonlocal move_steps_emitted
            ok_m, cm, rm, n = _move_cursor_smooth(
                inp,
                g,
                ad,
                target_hwnd,
                tx,
                ty,
                mode=mode_name,
                steps_override=steps if act == "move" else None,
                duration_ms=duration_ms if act == "move" else None,
                bounds=vdesk,
                deadline_mono=deadline_mono,
                held_vks=_held_vk_set(),
                baseline_down_vks=baseline_vks,
                check_takeover=True,
                curved=True,
                target_size=min(marker_bounds[2:]) if marker_bounds else None,
            )
            move_steps_emitted += n
            return ok_m, cm, rm

        try:
            hold_s = float(prof["click_hold_ms"]) / 1000.0
            dbl_gap_s = float(prof["dbl_gap_ms"]) / 1000.0

            if act == "move":
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, move_steps=move_steps_emitted)
            elif act == "click":
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, stage="before_down", move_steps=move_steps_emitted)
                if mode_name != "fast":
                    ad.clock.sleep(0.01)
                if before_click is not None and not before_click():
                    return _abort(ErrorCode.TARGET_CHANGED.value, "control_changed_before_click")
                actual_x, actual_y = ad.win32.get_cursor_pos()
                if max(abs(actual_x - cx), abs(actual_y - cy)) > 3:
                    return _abort(ErrorCode.PHYSICAL_INPUT.value, "cursor_missed_target")
                ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, down_f, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                if not ok:
                    return _abort(c, r, stage="at_down", move_steps=move_steps_emitted)
                held_buttons.append(up_f)
                ad.clock.sleep(hold_s)
                released_all, release_errors = _release_held_buttons(inp, held_buttons)
                if not released_all:
                    return _abort(ErrorCode.UNKNOWN_OUTCOME.value, "release_failed")
            elif act == "double_click":
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, stage="before_click_1", move_steps=move_steps_emitted)
                for ci in range(2):
                    ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, down_f, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                    if not ok:
                        return _abort(c, r, stage=f"before_click_{ci+1}_down")
                    held_buttons.append(up_f)
                    ad.clock.sleep(hold_s)
                    released_all, release_errors = _release_held_buttons(inp, held_buttons)
                    if not released_all:
                        return _abort(ErrorCode.UNKNOWN_OUTCOME.value, "release_failed")
                    if ci == 0:
                        ad.clock.sleep(dbl_gap_s)
            elif act in ("right_click", "middle_click"):
                d_flag, u_flag = (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP) if act == "right_click" else (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP)
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, move_steps=move_steps_emitted)
                ad.clock.sleep(0.01)
                ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, d_flag, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                if not ok:
                    return _abort(c, r)
                held_buttons.append(u_flag)
                ad.clock.sleep(hold_s)
                released_all, release_errors = _release_held_buttons(inp, held_buttons)
                if not released_all:
                    return _abort(ErrorCode.UNKNOWN_OUTCOME.value, "release_failed")
            elif act == "down":
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r)
                ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, down_f, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                if not ok:
                    return _abort(c, r)
            elif act == "up":
                inp.send_mouse_raw(0, cx, cy)
                inp.send_mouse_raw(up_f)
            elif act == "drag":
                tx, ty = int(to_x), int(to_y)
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, stage="before_down", move_steps=move_steps_emitted)
                ad.clock.sleep(0.015)
                ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, down_f, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                if not ok:
                    return _abort(c, r, stage="at_down")
                held_buttons.append(up_f)
                drag_path = build_motion_path(cx, cy, tx, ty, mode=mode_name, steps_override=steps, bounds=vdesk, curved=False)
                drag_dur_ms = int(prof["duration_ms"] if duration_ms is None else max(0, min(int(duration_ms), 2500)))
                step_sleep = (drag_dur_ms / 1000.0) / max(len(drag_path), 1) if drag_dur_ms > 0 else 0.0
                for px, py in drag_path:
                    ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, 0, px, py, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                    if not ok:
                        return _abort(c, r, steps_emitted=drag_steps_emitted)
                    drag_steps_emitted += 1
                    if step_sleep:
                        ad.clock.sleep(step_sleep)
                released_all, release_errors = _release_held_buttons(inp, held_buttons)
                if not released_all:
                    return _abort(ErrorCode.UNKNOWN_OUTCOME.value, "release_failed")
            elif act in ("scroll", "hscroll"):
                ok, c, r = _approach(cx, cy)
                if not ok:
                    return _abort(c, r, move_steps=move_steps_emitted)
                wflag = MOUSEEVENTF_WHEEL if act == "scroll" else MOUSEEVENTF_HWHEEL
                total_delta = int(delta) if delta else (-360 if act == "scroll" else 360)
                chunk_mag = int(prof["scroll_chunk"])
                sign = 1 if total_delta > 0 else -1
                rem = abs(total_delta)
                gap_s = float(prof["scroll_gap_ms"]) / 1000.0
                while rem > 0:
                    step_d = min(rem, chunk_mag) * sign
                    ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, wflag, data=step_d, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                    if not ok:
                        return _abort(c, r)
                    rem -= abs(step_d)
                    if rem > 0 and gap_s > 0:
                        ad.clock.sleep(gap_s)
        finally:
            if held_buttons:
                r_ok, r_err = _release_held_buttons(inp, held_buttons)
                released_all = released_all and r_ok
                release_errors += r_err

    # Closed-loop re-observation & verification (coordinates-first, zero screenshots!).
    phases.extend(["reobserve", "verify"])
    after_x, after_y = ad.win32.get_cursor_pos()
    after_fg = ad.win32.get_foreground_hwnd()
    target_xy = (int(to_x), int(to_y)) if act == "drag" and to_x is not None and to_y is not None else (cx, cy)
    cursor_matched = (abs(after_x - target_xy[0]) <= 3 and abs(after_y - target_xy[1]) <= 3) if act in ("move", "drag") else True
    focus_ok = (after_fg == target_hwnd) if target_hwnd else True
    verified = bool(released_all and cursor_matched and (focus_ok or act in ("click", "double_click", "right_click")))
    ver_method = "cursor_and_focus" if act in ("move", "drag") else ("focus_and_release" if focus_ok else "executed_focus_shifted")
    action_status = ActionStatus.VERIFIED.value if verified else (ActionStatus.EXECUTED.value if released_all else ActionStatus.BLOCKED.value)

    res: dict[str, Any] = {
        "ok": True,
        "status": "ok",
        "action_status": action_status,
        "code": ErrorCode.OK.value,
        "verified": verified,
        "verification_method": ver_method,
        "action": act,
        "mode": mode_name,
        "x": cx,
        "y": cy,
        "cursor_after": [after_x, after_y],
        "verification_scope": "input_only",
        "move_steps": move_steps_emitted,
        "released_all": released_all,
        "release_errors": release_errors,
        "overlay_marked": overlay_marked,
        "phases": phases,
        **_monitor_meta(target_xy[0], target_xy[1], ad),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    if act == "drag":
        res["from"] = [cx, cy]
        res["to"] = [int(to_x), int(to_y)]
        res["steps_emitted"] = drag_steps_emitted
    g.record_idempotency(request_id, res, payload=req_payload)
    return res


def mouse_draw_path(
    points: list[list[int]],
    button: str = "left",
    step_delay_ms: int | None = None,
    mode: str = "fast",
    show_marker: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
    deadline_s: float = 10.0,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    ad = adapters or default_adapters()
    g = gate or get_gate()
    mode_name, prof = resolve_motion_mode(mode)
    req_payload = {"action": "draw_path", "count": len(points or []), "button": button, "mode": mode_name}
    blocked = _guard_and_idem("draw_path", dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked
    if not points or len(points) < 2 or len(points) > 500:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "Need 2..500 [x, y] points"}
    if dry_run:
        return {"ok": True, "status": "dry_run", "action_status": ActionStatus.TARGET_FOUND.value, "code": ErrorCode.DRY_RUN.value, "points": len(points), "mode": mode_name}

    vdesk = ad.win32.get_virtual_desktop()
    for pt in points:
        if len(pt) != 2 or not _in_rect(int(pt[0]), int(pt[1]), vdesk):
            return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "point_outside_virtual_desktop"}

    deadline_mono = ad.clock.monotonic() + max(0.5, float(deadline_s))
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.OWNER_BUSY.value, "reason": "single_writer_busy"}
        target_hwnd = ad.win32.get_foreground_hwnd()
        ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(target_hwnd, ad)
        if not ok_tg:
            return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "reason": tg_reason, "requires_user": True}

        if show_marker:
            xs = [int(p[0]) for p in points]
            ys = [int(p[1]) for p in points]
            show_target_marker(x=min(xs), y=min(ys), width=max(8, max(xs) - min(xs)), height=max(8, max(ys) - min(ys)), label="Draw path", kind="box", duration_ms=1400,
                               cursor_ms=500 + len(points) * (12 if step_delay_ms is None else step_delay_ms))

        inp = _input_of(ad, target_hwnd)
        down_f, up_f = _button_flags(button)
        default_delay = 2 if mode_name == "fast" else (5 if mode_name == "balanced" else 10)
        delay = max(0, min(int(default_delay if step_delay_ms is None else step_delay_ms), 50)) / 1000.0
        drawn = 0
        held_buttons: list[int] = []
        baseline_vks = _snapshot_baseline_down_vks(ad)
        released_all = True
        release_errors = 0
        g.reset_cursor_baseline()

        def _held_vk_set() -> set[int]:
            return {_BUTTON_TO_VK[f] for f in held_buttons if f in _BUTTON_TO_VK}

        try:
            sx, sy = int(points[0][0]), int(points[0][1])
            ok, c, r, _n = _move_cursor_smooth(
                inp, g, ad, target_hwnd, sx, sy, mode=mode_name, bounds=vdesk, deadline_mono=deadline_mono, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks, check_takeover=True, curved=True
            )
            if not ok:
                return {"ok": False, "blocked": True, "action_status": _status_for_failure(c, r), "code": c, "reason": r, "points_drawn": 0, "released_all": True}
            ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, down_f, deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
            if not ok:
                return {"ok": False, "blocked": True, "action_status": _status_for_failure(c, r), "code": c, "reason": r, "points_drawn": 0, "released_all": True}
            held_buttons.append(up_f)
            drawn = 1
            for px, py in points[1:]:
                ok, c, r = _emit_guarded_mouse(inp, g, ad, target_hwnd, 0, int(px), int(py), deadline_mono=deadline_mono, check_takeover=True, held_vks=_held_vk_set(), baseline_down_vks=baseline_vks)
                if not ok:
                    released_all, release_errors = _release_held_buttons(inp, held_buttons)
                    return {"ok": False, "blocked": True, "action_status": _status_for_failure(c, r), "code": c, "reason": r, "points_drawn": drawn, "released_all": released_all, "release_errors": release_errors}
                drawn += 1
                if delay:
                    ad.clock.sleep(delay)
        finally:
            if held_buttons:
                r_ok, r_err = _release_held_buttons(inp, held_buttons)
                released_all = released_all and r_ok
                release_errors += r_err
    res = {
        "ok": True,
        "status": "ok",
        "action_status": ActionStatus.VERIFIED.value if released_all else ActionStatus.BLOCKED.value,
        "code": ErrorCode.OK.value,
        "verified": released_all,
        "points_drawn": drawn,
        "released_all": released_all,
        "release_errors": release_errors,
        "mode": mode_name,
    }
    g.record_idempotency(request_id, res, payload=req_payload)
    return res


def click_id(
    element_id: int,
    snapshot_id: str | None = None,
    button: str = "left",
    clicks: int = 1,
    expected_name: str | None = None,
    expected_role: str | None = None,
    mode: str = "fast",
    show_marker: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Click a cached element ONLY after strict target, identity, DPI, bounds, elevation & hit-test checks."""
    ad = adapters or default_adapters()
    g = gate or get_gate()
    req_payload = {"action": "click_id", "element_id": int(element_id), "snapshot_id": snapshot_id, "button": button, "clicks": int(clicks), "mode": mode}
    blocked = _guard_and_idem("click_id", dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked

    obs = get_observation(snapshot_id)
    if obs is None:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "snapshot_not_found_or_cleared"}
    if obs.session_id != g.session_id:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "snapshot_wrong_session"}
    if ad.clock.monotonic() > obs.expires_at:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "snapshot_expired"}
    if snapshot_id and obs.snapshot_id != snapshot_id:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "snapshot_id_mismatch"}
    from .screen_vision import native_current
    if obs.native_stamp and obs.native_stamp[1] >= 0 and not native_current(obs):
        return {"ok": False, "code": "STALE_VIEW", "detail": "uia_changed_rescan_required"}

    item = next((e for e in obs.elements if e.local_id == int(element_id)), None)
    if item is None:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.NOT_FOUND.value, "detail": f"element_id_{element_id}_missing"}
    if not item.visible or not item.enabled or not item.clickable:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "element_not_clickable_or_disabled"}
    if item.source == "ocr" and item.confidence < 0.7:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.AMBIGUOUS.value, "detail": "low_confidence_ocr_target"}
    if expected_role and item.role.lower() != expected_role.strip().lower():
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "element_role_mismatch"}
    if expected_name and expected_name.strip().lower() not in item.short_name.lower():
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "element_name_mismatch"}

    fg = ad.win32.get_foreground_hwnd()
    if fg != obs.hwnd:
        return {"ok": False, "action_status": ActionStatus.FOCUS_CHANGED.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "foreground_hwnd_changed"}
    if not ad.win32.is_window_valid(fg) or not ad.win32.is_window_visible(fg) or ad.win32.is_window_minimized(fg):
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "target_window_unavailable"}
    ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(fg, ad)
    if not ok_tg:
        return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "detail": tg_reason, "requires_user": True}

    live_pid, live_start = ad.win32.get_window_pid_and_start(fg)
    if live_pid != obs.process_id or (obs.process_start > 0 and abs(live_start - obs.process_start) > 1.0):
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "window_pid_or_process_reused"}

    live_dpi = ad.win32.get_dpi_for_hwnd(fg)
    if live_dpi != obs.dpi:
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "dpi_changed"}

    live_rect = ad.win32.get_client_rect_screen(fg)
    if rect_changed(live_rect, obs.client_rect_px, tolerance_px=4):
        return {"ok": False, "action_status": ActionStatus.STALE_CONTEXT.value, "code": ErrorCode.STALE_VIEW.value, "detail": "window_moved_or_resized"}

    cx, cy = item.cx, item.cy
    if ad.win32.window_from_point(cx, cy) != obs.hwnd:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.TARGET_CHANGED.value, "detail": "target_occluded_by_overlay"}

    act = "double_click" if clicks >= 2 and button == "left" else ("right_click" if button == "right" else "click")
    res = mouse_action(
        act,
        x=cx,
        y=cy,
        button=button,
        mode=mode,
        show_marker=show_marker,
        marker_label=f"#{item.local_id} {item.short_name[:40]}",
        marker_bounds=item.bounds_px,
        dry_run=dry_run,
        request_id=request_id,
        expected_hwnd=obs.hwnd,
        adapters=ad,
        gate=g,
    )
    res["element"] = item.to_compact()
    return res


def smart_scroll(
    direction: str = "down",
    amount: int = 3,
    window_title: str | None = None,
    x: int | None = None,
    y: int | None = None,
    mode: str = "fast",
    stop_on_end: bool = True,
    allow_visual_fallback: bool = True,
    show_marker: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
    deadline_s: float = 8.0,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Intelligent closed-loop scroll: UIA ScrollPattern position/end detection first, diff fallback only."""
    t0 = time.perf_counter()
    ad = adapters or default_adapters()
    g = gate or get_gate()
    mode_name, prof = resolve_motion_mode(mode)
    d = (direction or "down").strip().lower()
    if d not in ("down", "up", "left", "right"):
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "direction must be down, up, left, or right"}

    notches = max(1, min(int(amount), 15))
    req_payload = {"action": "smart_scroll", "direction": d, "amount": notches, "window_title": window_title, "mode": mode_name}
    blocked = _guard_and_idem("scroll", dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked

    phases: list[str] = ["observe"]
    if window_title:
        target_hwnd = ad.win32.find_hwnd_by_title(window_title) or 0
        if not target_hwnd or not ad.win32.is_window_valid(target_hwnd):
            return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "requested_window_not_found", "phases": phases}
    else:
        target_hwnd = ad.win32.get_foreground_hwnd()
    if not target_hwnd or not ad.win32.is_window_valid(target_hwnd):
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "no_active_window", "phases": phases}

    crect = ad.win32.get_client_rect_screen(target_hwnd)
    tx = int(x) if x is not None else int(crect[0] + max(1, crect[2] // 2))
    ty = int(y) if y is not None else int(crect[1] + max(1, crect[3] // 2))
    vdesk = ad.win32.get_virtual_desktop()
    if not _in_rect(tx, ty, vdesk):
        tx, ty = clamp_to_rect(tx, ty, vdesk)
    phases.append("locate")

    ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(target_hwnd, ad)
    if not ok_tg:
        return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "reason": tg_reason, "requires_user": True, "phases": phases}

    if dry_run:
        return {
            "ok": True,
            "status": "dry_run",
            "action_status": ActionStatus.TARGET_FOUND.value,
            "code": ErrorCode.DRY_RUN.value,
            "direction": d,
            "amount": notches,
            "x": tx,
            "y": ty,
            "mode": mode_name,
            "phases": phases,
            **_monitor_meta(tx, ty, ad),
        }

    is_vert = d in ("down", "up")
    wflag = MOUSEEVENTF_WHEEL if is_vert else MOUSEEVENTF_HWHEEL
    step_sign = -1 if d == "down" else (1 if d == "up" else (-1 if d == "left" else 1))
    wheel_step = int(prof["scroll_chunk"]) * step_sign
    pct_key = "vertical_percent" if is_vert else "horizontal_percent"
    able_key = "vertically_scrollable" if is_vert else "horizontally_scrollable"

    def _is_at_boundary(state: dict[str, Any] | None) -> tuple[bool, str]:
        if not state:
            return False, ""
        if not state.get(able_key, True):
            return True, "not_scrollable"
        pct = state.get(pct_key)
        if pct is None:
            return False, ""
        if d in ("down", "right") and float(pct) >= 99.5:
            return True, "at_bottom" if d == "down" else "at_right"
        if d in ("up", "left") and float(pct) <= 0.5:
            return True, "at_top" if d == "up" else "at_left"
        return False, ""

    deadline_mono = ad.clock.monotonic() + max(0.5, float(deadline_s))
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.OWNER_BUSY.value, "reason": "single_writer_busy", "phases": phases}
        phases.append("safety_check")
        before_scroll = get_scroll_state_safe(ad, target_hwnd)
        at_end_pre, end_reason_pre = _is_at_boundary(before_scroll)
        if stop_on_end and at_end_pre:
            phases.extend(["reobserve", "verify"])
            return {
                "ok": True,
                "status": "ok",
                "action_status": ActionStatus.VERIFIED.value,
                "code": ErrorCode.END_OF_CONTENT.value,
                "verified": True,
                "verification_method": "uia_scroll_pattern",
                "direction": d,
                "steps_executed": 0,
                "moved": False,
                "at_end": True,
                "end_reason": end_reason_pre,
                "before_scroll": before_scroll,
                "after_scroll": before_scroll,
                "phases": phases,
                **_monitor_meta(tx, ty, ad),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
            }

        if show_marker:
            show_target_marker(x=tx, y=ty, label=f"Scroll {d}", kind="ring", duration_ms=800,
                               cursor_ms=650 + notches * prof["scroll_gap_ms"])

        inp = _input_of(ad, target_hwnd)
        baseline_vks = _snapshot_baseline_down_vks(ad)
        g.reset_cursor_baseline()
        ok_mv, cm, rm, _n = _move_cursor_smooth(
            inp, g, ad, target_hwnd, tx, ty, mode=mode_name, bounds=vdesk, deadline_mono=deadline_mono, baseline_down_vks=baseline_vks, check_takeover=True
        )
        if not ok_mv:
            return {"ok": False, "blocked": True, "action_status": _status_for_failure(cm, rm), "code": cm, "reason": rm, "steps_executed": 0, "phases": phases}

        # Only initialize visual diff fallback when UIA ScrollPattern is unavailable.
        diff_baseline_ready = False
        if before_scroll is None and allow_visual_fallback and not browser_window(ad, target_hwnd):
            try:
                from .screen_vision import screen_diff

                d0 = screen_diff(region=list(crect) if crect[2] >= 20 and crect[3] >= 20 else None, save_baseline=True, adapters=ad, gate=g)
                diff_baseline_ready = bool(d0.get("ok"))
            except Exception:
                diff_baseline_ready = False

        phases.append("act")
        gap_s = float(prof["scroll_gap_ms"]) / 1000.0
        steps_exec = 0
        moved_any = False
        stagnant = 0
        at_end = False
        end_reason = ""
        ver_method = "uia_scroll_pattern" if before_scroll is not None else ("visual_diff_fallback" if diff_baseline_ready else "none")
        prev_pct = before_scroll.get(pct_key) if before_scroll else None
        last_scroll = before_scroll

        for _ in range(notches):
            ok_s, cs, rs = _emit_guarded_mouse(inp, g, ad, target_hwnd, wflag, data=wheel_step, deadline_mono=deadline_mono, check_takeover=True, baseline_down_vks=baseline_vks)
            if not ok_s:
                return {
                    "ok": False,
                    "blocked": True,
                    "action_status": _status_for_failure(cs, rs),
                    "code": cs,
                    "reason": rs,
                    "steps_executed": steps_exec,
                    "moved": moved_any,
                    "before_scroll": before_scroll,
                    "after_scroll": last_scroll,
                    "phases": phases,
                }
            steps_exec += 1
            if gap_s > 0:
                ad.clock.sleep(gap_s)

            cur_scroll = get_scroll_state_safe(ad, target_hwnd)
            if cur_scroll is not None:
                ver_method = "uia_scroll_pattern"
                last_scroll = cur_scroll
                cur_pct = cur_scroll.get(pct_key)
                if prev_pct is not None and cur_pct is not None and abs(float(cur_pct) - float(prev_pct)) >= 0.1:
                    moved_any = True
                    stagnant = 0
                else:
                    stagnant += 1
                prev_pct = cur_pct
                hit_end, why_end = _is_at_boundary(cur_scroll)
                if hit_end:
                    at_end = True
                    end_reason = why_end
                    if stop_on_end:
                        break
                if stop_on_end and stagnant >= 2:
                    at_end = True
                    end_reason = "no_scroll_delta"
                    break
            elif diff_baseline_ready:
                try:
                    from .screen_vision import screen_diff

                    dd = screen_diff(region=list(crect) if crect[2] >= 20 and crect[3] >= 20 else None, save_baseline=True, adapters=ad, gate=g)
                    if dd.get("ok") and dd.get("changed"):
                        moved_any = True
                        stagnant = 0
                    elif dd.get("ok"):
                        stagnant += 1
                        if stop_on_end and stagnant >= 2:
                            at_end = True
                            end_reason = "visual_no_change"
                            break
                except Exception:
                    pass

        phases.extend(["reobserve", "verify"])
        code = ErrorCode.END_OF_CONTENT.value if (at_end and not moved_any) else (ErrorCode.NO_MOVEMENT.value if (ver_method != "none" and not moved_any) else ErrorCode.OK.value)
        verified = moved_any or at_end
        res = {
            "ok": True,
            "status": "ok",
            "action_status": ActionStatus.VERIFIED.value if verified else ActionStatus.EXECUTED.value,
            "code": code,
            "verified": verified,
            "verification_method": ver_method,
            "direction": d,
            "mode": mode_name,
            "steps_executed": steps_exec,
            "moved": moved_any,
            "at_end": at_end,
            "end_reason": end_reason,
            "before_scroll": before_scroll,
            "after_scroll": last_scroll,
            "phases": phases,
            **_monitor_meta(tx, ty, ad),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
        g.record_idempotency(request_id, res, payload=req_payload)
        return res


_VK_MAP: dict[str, int] = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pgup": 0x21, "pgdn": 0x22,
    "plus": 0xBB, "minus": 0xBD,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
}


def send_hotkey(
    combo: str,
    mode: str = "fast",
    dry_run: bool = False,
    request_id: str | None = None,
    deadline_s: float = 3.0,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
    expected_hwnd: int | None = None,
    expected_field: str | None = None,
    browser_stamp: int | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    ad = adapters or default_adapters()
    g = gate or get_gate()
    mode_name, prof = resolve_motion_mode(mode)
    req_payload = {"action": "hotkey", "combo": combo}
    blocked = _guard_and_idem("hotkey", dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked
    parts = [p.strip().lower() for p in (combo or "").split("+") if p.strip()]
    vks: list[int] = []
    for p in parts:
        if p in _VK_MAP:
            vks.append(_VK_MAP[p])
        elif len(p) == 1 and p.isascii() and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": f"Unknown key token: {p}"}
    if {0x11, 0x12}.issubset(vks) and {0x58, 0x20, 0x4A}.intersection(vks):
        return {"ok": False, "blocked": True, "action_status": ActionStatus.PERMISSION_REQUIRED.value, "code": ErrorCode.PERMISSION_REQUIRED.value, "reason": "reserved_skydive_shortcut"}
    if not vks:
        return {"ok": False, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.INVALID_INPUT.value, "detail": "Empty hotkey"}
    if dry_run:
        return {"ok": True, "status": "dry_run", "action_status": ActionStatus.TARGET_FOUND.value, "code": ErrorCode.DRY_RUN.value, "hotkey": combo, "mode": mode_name}

    phases = ["observe", "locate", "safety_check"]
    deadline_mono = ad.clock.monotonic() + max(0.2, float(deadline_s))
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.OWNER_BUSY.value, "reason": "single_writer_busy", "phases": phases}
        target_hwnd = ad.win32.get_foreground_hwnd()
        if not target_hwnd or (expected_hwnd is not None and target_hwnd != expected_hwnd):
            return {"ok": False, "blocked": True, "action_status": ActionStatus.FOCUS_CHANGED.value, "code": ErrorCode.TARGET_CHANGED.value, "reason": "foreground_focus_lost", "phases": phases}
        ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(target_hwnd, ad)
        if not ok_tg:
            return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "reason": tg_reason, "requires_user": True, "phases": phases}

        inp = _input_of(ad, target_hwnd)
        held: list[int] = []
        baseline_vks = _snapshot_baseline_down_vks(ad)
        released_all = True
        release_errors = 0
        hold_s = float(prof["key_hold_ms"]) / 1000.0
        show_input_activity("Keyboard")
        phases.append("act")
        try:
            for vk in vks:
                if expected_field and not _field_matches(ad, target_hwnd, expected_field, browser_stamp):
                    return {"ok": False, "code": "TARGET_CHANGED", "detail": "focused_control_changed"}
                ok, c, r = _emit_guarded_vk(
                    inp,
                    g,
                    ad,
                    target_hwnd,
                    vk,
                    keyup=False,
                    deadline_mono=deadline_mono,
                    check_takeover=True,
                    held_vks=set(held),
                    baseline_down_vks=baseline_vks,
                )
                if not ok:
                    released_all, release_errors = _release_held_vks(inp, held)
                    return {
                        "ok": False,
                        "blocked": True,
                        "action_status": _status_for_failure(c, r),
                        "code": c,
                        "reason": r,
                        "released_all": released_all,
                        "release_errors": release_errors,
                        "phases": phases,
                    }
                held.append(vk)
                ad.clock.sleep(hold_s)
        finally:
            if held:
                r_ok, r_err = _release_held_vks(inp, held)
                released_all = released_all and r_ok
                release_errors += r_err

    phases.extend(["reobserve", "verify"])
    after_fg = ad.win32.get_foreground_hwnd()
    focus_same = after_fg == target_hwnd
    res = {
        "ok": released_all,
        "status": "ok" if released_all else "unknown",
        "action_status": ActionStatus.EXECUTED.value if released_all else ActionStatus.BLOCKED.value,
        "code": ErrorCode.OK.value if released_all else ErrorCode.UNKNOWN_OUTCOME.value,
        "verified": False,
        "verification_method": "key_release_only",
        "hotkey": combo,
        "mode": mode_name,
        "focus_preserved": focus_same,
        "released_all": released_all,
        "release_errors": release_errors,
        "phases": phases,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    g.record_idempotency(request_id, res, payload=req_payload)
    return res


def _one_draft(ad, g, hwnd, text, request_id, payload, deadline):
    """Avoid Enter/Tab key events in multiline prompts. No overwriting or splitting."""
    field = get_focused_element_safe(ad) or {}
    rid = field.get("runtime_id")
    write = getattr(ad.win32, "set_empty_editor", None)
    unavailable = {"ok": False, "code": "EDITOR_REQUIRED",
                   "detail": "Focus an empty editable UIA field. No keys sent."}
    if not write or not rid or field.get("is_password") or field.get("value_len") != 0:
        return unavailable
    def can_write():
        return _check_mid_action(g, ad, hwnd, deadline_mono=deadline, check_takeover=True, check_password=True)[0]
    result = {"ok": False, "code": "UNKNOWN_OUTCOME", "verified": False,
              "detail": "Cannot confirm the complete draft. Inspect the field before retrying."}
    if not can_write():
        return {"ok": False, "code": "TARGET_CHANGED", "blocked": True}
    g.record_idempotency(request_id, result, payload=payload)
    try:
        if not write(hwnd, rid, text, can_write):
            return unavailable
        expected = hashlib.sha256(text.encode()).hexdigest()[:16]
        for _ in range(8):
            if not can_write():
                break
            after = get_focused_element_safe(ad) or {}
            if after.get("runtime_id") != rid or after.get("is_password"):
                break
            if after.get("value_hash") == expected and after.get("value_len") == len(text):
                result = {"ok": True, "code": "OK", "verified": True, "typed_chars": len(text),
                          "enter": False, "verification_method": "uia_exact_text", "method": "single_draft"}
                break
            ad.clock.sleep(0.025)
    except Exception:
        pass  # ValuePattern may have written even when the provider disconnected.
    g.record_idempotency(request_id, result, payload=payload)
    return result


def _field_matches(ad, hwnd, expected, browser_stamp):
    if browser_stamp is not None:
        from .windows_engine import view
        result = view.call("field", hwnd=hwnd, id=expected, stamp=browser_stamp, timeout=0.4)
        return bool(result and result.get("ok"))
    info = get_focused_element_safe(ad) or {}
    return info.get("runtime_id") == expected and not info.get("is_password")


def _desktop_prompt_keys(ad, hwnd, field, text):
    # Antigravity's composer can silently discard VK_PACKET. Choose the layout
    # before typing, without replaying an uncertain write or using the clipboard.
    if not (field and field.get("name") == "Message input" and field.get("control_type") == 50003
            and field.get("runtime_id") and not field.get("is_password") and text.isascii()
            and text.isprintable() and hasattr(ad.win32, "printable_keys")):
        return None
    pid, _ = ad.win32.get_window_pid_and_start(hwnd)
    if ad.win32.get_window_process_name(pid).casefold() == "antigravity.exe":
        return ad.win32.printable_keys(hwnd, text)
    return None


def type_unicode_text(
    text: str,
    press_enter: bool = False,
    chunk_size: int = 1,
    pacing_ms: int | None = None,
    mode: str = "fast",
    verify_text: bool = True,
    dry_run: bool = False,
    request_id: str | None = None,
    deadline_s: float = 15.0,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
    expected_hwnd: int | None = None,
    expected_field: str | None = None,
    browser_stamp: int | None = None,
) -> dict[str, Any]:
    """Focus-locked chunked Unicode typing (incl. Hindi/Devanagari & emoji) with pacing & post-action validation."""
    t0 = time.perf_counter()
    ad = adapters or default_adapters()
    g = gate or get_gate()
    mode_name, prof = resolve_motion_mode(mode)
    # Normalize CRLF/CR to LF so Enter isn't emitted twice or as stray U+000D.
    norm_text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if security_guard.sensitive(norm_text):
        return security_guard.blocked()
    req_payload = {"action": "type_text", "text": norm_text, "press_enter": press_enter}
    blocked = _guard_and_idem("type_text", dry_run, g, request_id, payload=req_payload)
    if blocked:
        return blocked
    draft = len(norm_text) > 2000 or (hasattr(ad.win32, "set_empty_editor") and
                                     ("\n" in norm_text or "\t" in norm_text))
    if len(norm_text) > 65536 or "\x00" in norm_text or (draft and press_enter):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "Use one draft up to 65536 chars without press_enter."}
    if dry_run:
        return {"ok": True, "status": "dry_run", "action_status": ActionStatus.TARGET_FOUND.value, "code": ErrorCode.DRY_RUN.value, "chars": len(norm_text), "enter": press_enter, "mode": mode_name}

    phases = ["observe", "locate", "safety_check"]
    deadline_mono = ad.clock.monotonic() + max(0.5, float(deadline_s))
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.OWNER_BUSY.value, "reason": "single_writer_busy", "phases": phases}
        target_hwnd = ad.win32.get_foreground_hwnd()
        if not target_hwnd or (expected_hwnd is not None and target_hwnd != expected_hwnd):
            return {"ok": False, "blocked": True, "action_status": ActionStatus.FOCUS_CHANGED.value, "code": ErrorCode.TARGET_CHANGED.value, "reason": "foreground_focus_lost", "phases": phases}
        ok_tg, tg_code, tg_status, tg_reason = _target_window_guard(target_hwnd, ad)
        if not ok_tg:
            return {"ok": False, "blocked": True, "action_status": tg_status, "code": tg_code, "reason": tg_reason, "requires_user": True, "phases": phases}
        if browser_stamp is not None and not (expected_field and not draft and chunk_size == 1 and not press_enter):
            return {"ok": False, "code": "INVALID_INPUT", "detail": "Browser typing requires a guarded field."}
        # With a native browser stamp the worker checks IsPassword and the runtime
        # ID before every character, including the first. No second COM client.
        if browser_stamp is None and ad.win32.is_focused_password_field():
            return {"ok": False, "blocked": True, "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.PROTECTED_TARGET.value, "reason": "password_or_protected_field", "requires_user": True, "phases": phases}

        show_input_activity("Typing", min(15000, 650 + len(norm_text) * (prof["type_pacing_ms"] + 4)))
        if draft:
            return _one_draft(ad, g, target_hwnd, norm_text, request_id, req_payload, deadline_mono)
        before_focus = get_focused_element_safe(ad) if verify_text else None
        if before_focus and not expected_field:
            expected_field = before_focus.get("runtime_id")
        keys = _desktop_prompt_keys(ad, target_hwnd, before_focus, norm_text) if browser_stamp is None else None
        if keys and press_enter:
            return {"ok": False, "code": "INVALID_INPUT", "detail": "Verify the prompt before sending it."}
        inp = _input_of(ad, target_hwnd)
        step = 1 if keys else max(1, min(int(chunk_size), 4))
        pace_s = max(0, min(int(prof["type_pacing_ms"] if pacing_ms is None else pacing_ms), 120)) / 1000.0
        baseline_vks = set() if keys else _snapshot_baseline_down_vks(ad)
        held_enter: list[int] = []
        typed = 0
        phases.append("act")
        try:
            for i in range(0, len(norm_text), step):
                started = ad.clock.monotonic()
                if expected_field and not _field_matches(ad, target_hwnd, expected_field, browser_stamp):
                    return {"ok": False, "code": "TARGET_CHANGED", "typed_chars": typed,
                            "detail": "focused_control_changed"}
                ok, c, r = _check_mid_action(
                    g,
                    ad,
                    target_hwnd,
                    deadline_mono=deadline_mono,
                    check_takeover=True,
                    check_password=not expected_field,  # Field guard below also checks password.
                    held_vks=set(held_enter),
                    baseline_down_vks=baseline_vks,
                )
                if not ok:
                    return {
                        "ok": False,
                        "blocked": True,
                        "action_status": _status_for_failure(c, r),
                        "code": c,
                        "reason": r,
                        "typed_chars": typed,
                        "released_all": True,
                        "phases": phases,
                    }
                for ch in norm_text[i : i + step]:
                    if keys:
                        held = []
                        try:
                            for vk in keys[ch]:
                                ok, code, reason = _emit_guarded_vk(
                                    inp, g, ad, target_hwnd, vk, deadline_mono=deadline_mono,
                                    check_takeover=True, held_vks=set(held))
                                if not ok:
                                    return {"ok": False, "code": code, "reason": reason, "typed_chars": typed}
                                held.append(vk)
                        finally:
                            released, _ = _release_held_vks(inp, held)
                        if not released:
                            return {"ok": False, "code": "UNKNOWN_OUTCOME", "released_all": False, "typed_chars": typed}
                    elif inp.send_unicode_char(ch) < 1:
                        return {"ok": False, "status": "unknown", "action_status": ActionStatus.BLOCKED.value, "code": ErrorCode.UNKNOWN_OUTCOME.value, "typed_chars": typed, "phases": phases}
                    typed += 1
                if pace_s > 0 and (i + step) < len(norm_text):
                    # Let the fast profile include UIA and pipe latency in each interval.
                    remaining = pace_s
                    if mode_name == "fast" and pacing_ms is None:
                        remaining -= ad.clock.monotonic() - started
                    if remaining > 0:
                        ad.clock.sleep(remaining)
            if press_enter:
                ok, c, r = _emit_guarded_vk(
                    inp, g, ad, target_hwnd, 0x0D, keyup=False, deadline_mono=deadline_mono, check_takeover=True, baseline_down_vks=baseline_vks
                )
                if not ok:
                    return {"ok": False, "blocked": True, "action_status": _status_for_failure(c, r), "code": c, "reason": r, "typed_chars": typed, "released_all": True, "phases": phases}
                held_enter.append(0x0D)
                ad.clock.sleep(float(prof["key_hold_ms"]) / 1000.0)
                _release_held_vks(inp, held_enter)
        finally:
            if held_enter:
                _release_held_vks(inp, held_enter)

    phases.extend(["reobserve", "verify"])
    after_fg = ad.win32.get_foreground_hwnd()
    focus_ok = after_fg == target_hwnd
    verified = False
    ver_method = "focus_only"
    action_status = ActionStatus.EXECUTED.value
    if not focus_ok and not press_enter:
        action_status = ActionStatus.FOCUS_CHANGED.value
        ver_method = "focus_lost_after_type"
    elif verify_text and before_focus is not None and not before_focus.get("is_password"):
        after_focus = get_focused_element_safe(ad)
        # Chromium can publish the final character after the key-up. Poll
        # readback only, and only for a draft that started in an empty field.
        if keys and before_focus.get("value_len") == 0:
            for delay in (.012, .025, .05, .08):
                if (not after_focus or after_focus.get("is_password")
                        or after_focus.get("runtime_id") != expected_field
                        or after_focus.get("value_len", len(norm_text)) >= len(norm_text)
                        or g.get_effective_pause()[0]):
                    break
                ad.clock.sleep(delay)
                focus_ok = ad.win32.get_foreground_hwnd() == target_hwnd
                if not focus_ok or g.get_effective_pause()[0]:
                    break
                after_focus = get_focused_element_safe(ad)
        if after_focus is not None and not after_focus.get("is_password"):
            b_hash = before_focus.get("value_hash")
            a_hash = after_focus.get("value_hash")
            b_len = before_focus.get("value_len")
            a_len = after_focus.get("value_len")
            if b_hash is not None and a_hash is not None:
                same_field = all(before_focus.get(k) == after_focus.get(k)
                                 for k in ("runtime_id", "automation_id", "role"))
                if not same_field:
                    ver_method = "field_changed"
                elif focus_ok and a_hash == hashlib.sha256(norm_text.encode()).hexdigest()[:16] and a_len == len(norm_text):
                    verified = True
                    ver_method = "uia_exact_text"
                    action_status = ActionStatus.VERIFIED.value
                elif a_hash != b_hash or (b_len is not None and a_len != b_len):
                    ver_method = "uia_changed_unconfirmed"
                elif norm_text and not press_enter:
                    ver_method = "uia_value_unchanged"
    res = {
        "ok": True,
        "status": "ok",
        "action_status": action_status,
        "code": ErrorCode.OK.value,
        "verified": verified,
        "verification_method": ver_method,
        "typed_chars": typed,
        "enter": press_enter,
        "focus_preserved": focus_ok,
        "released_all": True,
        "mode": mode_name,
        "phases": phases,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
    }
    g.record_idempotency(request_id, res, payload=req_payload)
    return res
