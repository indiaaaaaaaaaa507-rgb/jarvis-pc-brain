"""Lightweight, non-destructive Named Pipe bridge from PC-Brain to Skydive overlay.

Visual markers are strictly best-effort and never block input actions when the overlay is unavailable
or running an older binary (falls back cleanly to box/circle/arrow/ripple IPC commands).
Human consent prompts (`request_user_consent`) ALWAYS fail closed.
"""

from __future__ import annotations

import os
from typing import Any

TARGET_MARKER_PREFIX = "pcbrain-target"


def _send_overlay(payload: dict[str, Any], *, timeout_s: float = 0.25, ensure: bool = False) -> dict[str, Any] | None:
    if os.environ.get("PC_BRAIN_DISABLE_OVERLAY_BRIDGE") == "1":
        return None
    try:
        from skydive_overlay.ipc_client import ensure_overlay_running, send_command

        host = os.environ.get("JARVIS_HOST", "local")
        msg = {**payload, "source": host}
        if ensure:
            ensure_overlay_running()
        return send_command(msg, connect_timeout_s=0.05 if not ensure else 1.5, response_timeout_s=timeout_s)
    except Exception:
        return None


def show_target_marker(
    *,
    x: float,
    y: float,
    width: float | None = None,
    height: float | None = None,
    from_xy: tuple[float, float] | None = None,
    label: str = "",
    kind: str = "auto",  # auto | ring | box | arrow | ripple
    color: str = "#38BDF8",
    duration_ms: int = 1800,
    marker_id: str = TARGET_MARKER_PREFIX,
    show_ripple: bool = False,
    cursor_ms: int = 0,
) -> dict[str, Any]:
    """Draw a non-destructive click-through target indicator in physical screen pixels."""
    dur = max(250, min(int(duration_ms), 15_000))
    has_box = width is not None and height is not None and width >= 4 and height >= 4
    cx = x + (width / 2.0 if has_box else 0.0)
    cy = y + (height / 2.0 if has_box else 0.0)

    payload: dict[str, Any] = {
        "cmd": "marker",
        "id": marker_id,
        "kind": kind,
        "x": float(x),
        "y": float(y),
        "cx": float(cx),
        "cy": float(cy),
        "label": (label or "")[:80],
        "color": color,
        "duration_ms": dur,
        "show_ripple": bool(show_ripple),
        "cursor_ms": cursor_ms,
    }
    if has_box:
        payload["width"] = float(width)
        payload["height"] = float(height)
    if from_xy is not None:
        payload["from_x"] = float(from_xy[0])
        payload["from_y"] = float(from_xy[1])

    resp = _send_overlay(payload)
    if resp is not None and resp.get("ok"):
        return {"ok": True, "overlay_marked": True, "mode": "atomic_marker", "id": marker_id}

    # If the live daemon is paused, stop cleanly without retrying individual shapes.
    if resp is not None and resp.get("paused"):
        return {"ok": False, "overlay_marked": False, "paused": True, "reason": resp.get("pause_reason") or "paused"}

    # Backward-compatible fallback for older running AntigravitySkydive.exe lacking `cmd="marker"`.
    if resp is not None and "unknown_command" in str(resp.get("error", "")):
        sent = 0
        if has_box and kind in ("auto", "box"):
            r = _send_overlay(
                {"cmd": "box", "id": f"{marker_id}-box", "x": x, "y": y, "width": width, "height": height, "label": label[:80], "color": color, "duration_ms": dur}
            )
            sent += int(bool(r and r.get("ok")))
        elif kind in ("auto", "ring"):
            r = _send_overlay(
                {"cmd": "circle", "id": f"{marker_id}-ring", "x": cx, "y": cy, "radius": 28, "label": label[:80], "color": color, "duration_ms": dur}
            )
            sent += int(bool(r and r.get("ok")))
        if from_xy is not None and kind in ("auto", "arrow"):
            dx, dy = cx - from_xy[0], cy - from_xy[1]
            if (dx * dx + dy * dy) >= 2500:
                r = _send_overlay(
                    {"cmd": "arrow", "id": f"{marker_id}-arrow", "x1": from_xy[0], "y1": from_xy[1], "x2": cx, "y2": cy, "color": "#F59E0B", "duration_ms": dur}
                )
                sent += int(bool(r and r.get("ok")))
        if show_ripple or kind == "ripple":
            r = _send_overlay({"cmd": "ripple", "id": f"{marker_id}-ripple", "x": cx, "y": cy, "color": "#22C55E", "duration_ms": min(dur, 900)})
            sent += int(bool(r and r.get("ok")))
        return {"ok": sent > 0, "overlay_marked": sent > 0, "mode": "legacy_fallback", "id": marker_id}

    return {"ok": False, "overlay_marked": False, "mode": "unavailable"}


def show_input_activity(action: str, cursor_ms: int = 650) -> None:
    """Only generic action labels, never keystrokes, field values or URLs."""
    _send_overlay({"cmd": "activity", "tool": action, "cursor_ms": cursor_ms}, timeout_s=0.10)


def clear_target_marker(prefix: str = TARGET_MARKER_PREFIX) -> bool:
    resp = _send_overlay({"cmd": "clear_prefix", "prefix": prefix})
    return bool(resp and resp.get("ok"))


def show_status_banner(text: str, status: str = "acting", duration_ms: int = 2400) -> bool:
    resp = _send_overlay({"cmd": "banner", "text": text[:140], "status": status, "duration_ms": max(0, int(duration_ms))})
    return bool(resp and resp.get("ok"))


def request_user_consent(title: str, details: str, risk: str = "medium", timeout_seconds: int = 45) -> dict[str, Any]:
    """Ask the human via Skydive's capture-excluded Allow/Deny dialog. Strictly fail-closed."""
    timeout_s = max(5, min(300, int(timeout_seconds)))
    resp = _send_overlay(
        {"cmd": "confirm", "title": title[:120], "details": details[:1000], "risk": risk, "timeout_seconds": timeout_s},
        timeout_s=float(timeout_s) + 10.0,
        ensure=False,
    )
    if not resp or not isinstance(resp, dict):
        return {"ok": False, "approved": False, "reason": "consent_dialog_unavailable"}
    return {
        "ok": bool(resp.get("ok", False)),
        "approved": resp.get("approved") is True,
        "reason": str(resp.get("reason") or ("user_approved" if resp.get("approved") else "denied")),
        "paused": bool(resp.get("paused", False)),
    }
