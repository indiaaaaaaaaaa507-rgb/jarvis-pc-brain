"""Shortcut-first, 1-call smart actions to eliminate slow multi-turn tool chains."""

from __future__ import annotations

import time
from typing import Any

from .adapters import AdapterBundle, default_adapters
from .gate import GateService, get_gate
from .input_control import send_hotkey, type_unicode_text
from .models import ErrorCode
from .search_apps import open_url, window_action
from . import security_guard

# Safe built-in Windows/Browser/App shortcut presets (no security/destructive shortcuts!)
SHORTCUT_PRESETS: dict[str, str] = {
    "explorer": "win+e",
    "settings": "win+i",
    "desktop": "win+d",
    "switch_app": "alt+tab",
    "new_tab": "ctrl+t",
    "close_tab": "ctrl+w",
    "reopen_tab": "ctrl+shift+t",
    "next_tab": "ctrl+tab",
    "prev_tab": "ctrl+shift+tab",
    "address_bar": "ctrl+l",
    "refresh": "f5",
    "find": "ctrl+f",
    "save": "ctrl+s",
    "undo": "ctrl+z",
    "redo": "ctrl+y",
    "copy": "ctrl+c",
    "paste": "ctrl+v",
    "select_all": "ctrl+a",
    "play_pause": "space",
    "fullscreen": "f11",
    "mute": "m",
    "screenshot_snip": "win+shift+s",
    "task_manager": "ctrl+shift+esc",
    "new_window": "ctrl+n",
    "back": "alt+left",
    "forward": "alt+right",
    "history": "ctrl+h",
    "downloads": "ctrl+j",
    "tab_search": "ctrl+shift+a",
    "last_tab": "ctrl+9",
    "first_tab": "ctrl+1",
    "next_match": "f3",
    "previous_match": "shift+f3",
    "reload_no_cache": "ctrl+shift+r",
    "zoom_reset": "ctrl+0",
    "top": "ctrl+home",
    "bottom": "ctrl+end",
    "page_down": "pgdn",
    "page_up": "pgup",
    "switch_window": "alt+tab",
    "task_view": "win+tab",
    "windows_search": "win+s",
    "notification_center": "win+n",
    "quick_settings": "win+a",
    "properties": "alt+enter",
    "parent_folder": "alt+up",
    "search_folder": "ctrl+e",
    "select_address": "alt+d",
    "next_desktop": "win+ctrl+right",
    "previous_desktop": "win+ctrl+left",
    "select_line": "shift+end",
    "select_word": "ctrl+shift+right",
    "line_start": "home",
    "line_end": "end",
    "word_left": "ctrl+left",
    "word_right": "ctrl+right",
    "paste_plain": "ctrl+shift+v",
    "escape": "esc",
    "zoom_in": "ctrl+plus",
    "zoom_out": "ctrl+minus",
}


def smart_action(
    preset: str | None = None,
    focus_target: str | None = None,
    hotkey: str | None = None,
    url: str | None = None,
    browser: str = "auto",
    type_text: str | None = None,
    press_enter: bool = False,
    dry_run: bool = False,
    request_id: str | None = None,
    adapters: AdapterBundle | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    """Execute a safe 1-call shortcut-first sequence: optional focus -> preset/hotkey/url/text."""
    t0 = time.perf_counter()
    ad = adapters or default_adapters()
    g = gate or get_gate()

    dec = g.authorize("smart_action", dry_run=dry_run)
    if not dec.allowed:
        return {
            "ok": False,
            "blocked": True,
            "status": "blocked",
            "code": dec.code.value,
            "reason": dec.reason,
            "requires_user": dec.requires_user,
        }

    if any(security_guard.sensitive(v) for v in (type_text, url, focus_target)):
        return security_guard.blocked()
    combo = hotkey
    if preset:
        key = preset.strip().lower()
        if key not in SHORTCUT_PRESETS:
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": f"unknown_preset:{key}", "available": sorted(SHORTCUT_PRESETS.keys())}
        combo = SHORTCUT_PRESETS[key]

    if (preset and hotkey) or (url and (combo or type_text)):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value,
                "detail": "Use one shortcut. Open URLs separately and verify the resulting window first."}
    if preset and key == "close_tab":
        if type_text or press_enter:
            return {"ok": False, "code": "INVALID_INPUT", "detail": "Close a tab as a separate command."}
        from .tasks import Intent, execute
        target_name = focus_target or (browser if browser != "auto" else "")
        return execute(Intent("shortcut", "close_tab", target_name), dry_run=dry_run, request_id=request_id,
                       adapters=ad, gate=g)
    if combo:
        check = send_hotkey(combo, dry_run=True, adapters=ad, gate=g)
        if not check["ok"]:
            return check
    if type_text and (len(type_text) > 65536 or "\x00" in type_text or
                      (press_enter and (len(type_text) > 2000 or "\n" in type_text or "\r" in type_text or "\t" in type_text))):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "Use one draft up to 65536 chars without press_enter."}
    if not (focus_target or combo or url or type_text):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "empty_action"}

    steps: list[dict[str, Any]] = []
    def result(step: str, r: dict[str, Any]) -> dict[str, Any] | None:
        summary = {"step": step, "ok": r["ok"], "code": r.get("code")}
        if step == "type":
            summary["typed"] = r.get("typed_chars", 0)
            summary["verified"] = r.get("verified", False)
            summary["verification"] = r.get("verification_method")
        if step == "hotkey":
            summary["keys_released"] = r.get("released_all")
        steps.append(summary)
        if not r["ok"]:
            return {**r, "steps": steps, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}
        return None

    # Hold the same cross-process mutex from focus through the last keystroke.
    # Never let the other host take focus between two substeps.
    from contextlib import nullcontext
    with (nullcontext(True) if dry_run else g.acquire_writer(timeout_s=0.5)) as got:
        if not got:
            return {"ok": False, "blocked": True, "code": ErrorCode.OWNER_BUSY.value}
        def options(suffix: str) -> dict[str, Any]:
            return dict(adapters=ad, gate=g, dry_run=dry_run,
                        request_id=f"{request_id}:{suffix}" if request_id else None)

        target = None
        if focus_target:
            focused = window_action("focus", focus_target, **options("focus"))
            if failure := result("focus", focused):
                return failure
            target = focused["hwnd"]
        elif not dry_run and (combo or type_text):
            target = ad.win32.get_foreground_hwnd()
        if url:
            opened = open_url(url, browser=browser, **options("url"))
            if failure := result("url", opened):
                return failure
            if "search_verified" in opened or "plan" in opened:
                return {**opened, "steps": steps, "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}
        if combo:
            if failure := result("hotkey", send_hotkey(combo, expected_hwnd=target, **options("hk"))):
                return failure
        if type_text:
            if not dry_run and combo:
                ad.clock.sleep(0.05)
            typed = type_unicode_text(type_text, press_enter=press_enter, chunk_size=4,
                                      expected_hwnd=target, **options("type"))
            if failure := result("type", typed):
                return failure
    return {"ok": True, "status": "dry_run" if dry_run else "ok",
            "verified": bool(steps and steps[-1].get("verified")),
            "code": ErrorCode.DRY_RUN.value if dry_run else ErrorCode.OK.value, "steps": steps,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2)}
