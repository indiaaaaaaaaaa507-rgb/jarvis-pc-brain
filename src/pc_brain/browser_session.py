"""Guarded foreground UI Automation shared by interactive browser commands."""
from __future__ import annotations

import hashlib
import re

from .adapters import get_focused_element_safe
from .config import is_protected_window_title
from .input_control import _target_window_guard, mouse_action
from .search_apps import window_action
from .windows_engine import view

BROWSERS = {"brave": "brave", "chrome": "chrome", "edge": "msedge"}


class Interrupted(Exception):
    def __init__(self, code, reason):
        self.code, self.reason = code, reason


def _checked(result):
    if not result or not result.get("ok"):
        r = result or {}
        raise Interrupted(r.get("code", "VIEW_UNAVAILABLE"),
                          r.get("detail") or r.get("reason") or "Could not confirm the browser control.")
    return result


def _unique(items, message):
    if len(items) != 1:
        raise Interrupted("AMBIGUOUS" if items else "TARGET_NOT_FOUND", message)
    return items[0]


def _browser(ad, requested):
    w = ad.win32
    hwnd = w.get_foreground_hwnd()
    def process(handle):
        pid, _ = w.get_window_pid_and_start(handle)
        return w.get_window_process_name(pid).casefold().removesuffix(".exe")
    active = process(hwnd)
    name = next((k for k, v in BROWSERS.items() if v == active), None)
    if name and requested in ("auto", name):
        return hwnd, name
    if requested == "auto":
        raise Interrupted("TARGET_NOT_FOUND", "Focus a browser or specify Brave, Chrome or Edge.")
    hwnd = w.find_hwnd_by_title(BROWSERS[requested])
    if not hwnd or process(hwnd) != BROWSERS[requested]:
        raise Interrupted("TARGET_NOT_FOUND", f"Focus the intended {requested} window and profile.")
    return hwnd, requested


class BrowserSession:
    def __init__(self, browser, ad, gate):
        self.browser = browser
        self.ad, self.win, self.gate = ad, ad.win32, gate
        self.clock = ad.clock
        self.stage = "focus_browser"
        self.completed = []
        self.deadline = self.clock.monotonic() + 12
        self.stamp = None
        self._dialog_check_after = 0.0
        self._missing_since = None

    def focus(self):
        self.hwnd, self.browser = _browser(self.ad, self.browser)
        self.identity = self.win.get_window_pid_and_start(self.hwnd)
        if (not all(self.identity) or
                self.win.get_window_process_name(self.identity[0]).casefold().removesuffix(".exe") != BROWSERS[self.browser]):
            raise Interrupted("TARGET_CHANGED", "Browser identity unavailable.")
        allowed, code, _, reason = _target_window_guard(self.hwnd, self.ad)
        if not allowed:
            raise Interrupted(code, reason)
        if self.gate.get_effective_pause()[0]:
            raise Interrupted("PAUSED", "Browser command paused.")
        if self.win.get_foreground_hwnd() != self.hwnd:
            _checked(window_action("focus", str(self.hwnd), adapters=self.ad, gate=self.gate))
        self.check()

    def check(self):
        if self.gate.get_effective_pause()[0]:
            raise Interrupted("PAUSED", "Browser command paused.")
        if self.clock.monotonic() >= self.deadline:
            raise Interrupted("TIMEOUT", "Browser command timed out.")
        if (self.win.get_foreground_hwnd() != self.hwnd or
                self.win.get_window_pid_and_start(self.hwnd) != self.identity or
                is_protected_window_title(self.win.get_window_title(self.hwnd))):
            raise Interrupted("TARGET_CHANGED", "Browser focus or window changed.")

    def _check_browser_dialog(self, title):
        # A Chromium profile chooser is a separate window with no selected tab.
        # Only inspect dialogs after a failed browser read. Never
        # return the profile list or choose an account on behalf of the user.
        name = {"brave": "Brave", "chrome": "Google Chrome"}.get(self.browser)
        now = self.clock.monotonic()
        if self._missing_since is None:
            self._missing_since = now
        # Avoid scanning the whole tree for transient document replacement.
        if self.stage == "inspect_browser" and title != name and now - self._missing_since < .12:
            return
        if (now < self._dialog_check_after
                or self.stamp is not None or self.stage not in ("inspect_browser", "locate")):
            return
        self.check()
        self._dialog_check_after = now + .35
        result = view.call("scan", hwnd=self.hwnd, pid=self.identity[0], timeout=1.0)
        self.check()
        if not result or not result.get("ok") or self.win.get_window_title(self.hwnd) != title:
            return
        labels = {(row["role"], row["name"].strip().replace("’", "'")) for row in result["rows"]}
        heading = "Who's using Brave?" if self.browser == "brave" else "Who's using Chrome?"
        if (name and title == name and any((role, heading) in labels for role in ("Pane", "Text", "Document"))
                and any(("Button", label) in labels for label in ("Guest mode", "Guest", "Add profile"))):
            raise Interrupted("PROFILE_REQUIRED", f"Select a {name} profile or Guest mode first. No input sent.")
        if (any(role == "Window" for role, _ in labels) and ("Button", "Cancel") in labels
                and (not any(role == "TabItem" for role, _ in labels)
                     or any(role == "Window" and re.match(r"^open .+\?$", label, re.I) for role, label in labels))):
            raise Interrupted("DIALOG_OPEN", "Resolve the browser dialog first. No input sent.")

    def read(self, scope="search", *, reuse=False):
        self.check()
        context = (self.gate.session_id, self.identity, self.win.get_dpi_for_hwnd(self.hwnd),
                   self.win.get_client_rect_screen(self.hwnd), self.win.get_window_title(self.hwnd))
        result = view.call("browser", hwnd=self.hwnd, pid=self.identity[0], scope=scope,
                           context=hashlib.sha256(repr(context).encode()).hexdigest()[:24],
                           stamp=self.stamp, reuse=reuse, timeout=2 if scope == "map" else 1.5)
        self.check()
        if result and result.get("code") == "PAGE_UNAVAILABLE":
            self._check_browser_dialog(context[-1])
        page = _checked(result)
        if scope == "state" and page.get("tab"):
            if page.get("stamp", self.stamp) != self.stamp:
                raise Interrupted("TARGET_CHANGED", "Browser view changed.")
            return page
        self.stamp = page.get("stamp")
        tabs = [r for r in page["rows"] if r["role"] == "TabItem" and r.get("zone", "tab") == "tab"]
        current = _unique([t for t in tabs if t["selected"] and t["id"]], "Cannot identify the selected tab.")
        return {**page, "tabs": tabs, "tab": current["id"]}

    def wait(self, predicate, seconds, detail, *, tab=None, state_first=False, scope="search",
             reuse_first=False):
        end = self.clock.monotonic() + seconds
        refresh = self.clock.monotonic() + .4
        com_failures = 0
        delay = 0.025
        while True:
            self.check()
            try:
                # A single-page navigation often keeps the same live document.
                # Reacquire it after replacement, and periodically while waiting.
                light = state_first and self.stamp is not None and self.clock.monotonic() < refresh
                try:
                    reuse, reuse_first = reuse_first and not light, False
                    page = self.read("state" if light else scope, reuse=reuse)
                except Interrupted as exc:
                    if not light or exc.code not in ("TARGET_CHANGED", "ElementNotAvailableException"):
                        raise
                    # Observation only. The original selected tab must still match.
                    page = self.read()
                    light = False
                if not light:
                    refresh = self.clock.monotonic() + .4
                if tab and page["tab"] != tab:
                    raise Interrupted("TARGET_CHANGED", "Selected tab changed.")
                if predicate(page):
                    return page
            except Interrupted as exc:
                # During a navigation Chromium can detach a UIA subtree while
                # it is being read. Retry only observations, never input.
                if exc.code == "COMException" and com_failures < 2:
                    com_failures += 1
                elif exc.code not in ("PAGE_UNAVAILABLE", "ElementNotAvailableException"):
                    raise
            if self.clock.monotonic() >= end:
                raise Interrupted("UNKNOWN_OUTCOME", detail)
            self.clock.sleep(delay)
            delay = min(0.045 if state_first else 0.18, delay * 1.7)

    def click(self, row, label, *, hover=False, close_tab=None, preflight=None, refresh_field=None):
        self.check()
        if self.gate.check_user_takeover(self.win.get_cursor_pos()):
            raise Interrupted("PHYSICAL_INPUT", "Pointer moved during lookup. Input stopped.")
        if not row["enabled"] or not row["id"]:
            raise Interrupted("TARGET_CHANGED", "Control unavailable.")
        left, top, width, height = row["rect"]
        x, y = left + width // 2, top + height // 2
        dpi = self.win.get_dpi_for_hwnd(self.hwnd)
        def still_under_cursor():
            extra = {"closeTab": close_tab} if close_tab else {}
            # Loading pages can reflow. Refresh the stamp once. Only a pending
            # point lookup can wait two more frames after that refresh.
            delays = (0, .008, .016, .032, .032, .064) if refresh_field else (0, .008, .016)
            for step, delay in enumerate(delays):
                if delay:
                    self.clock.sleep(delay)
                self.check()
                if step == 3 and not refresh_field(x, y):
                    return False
                px, py = self.win.get_cursor_pos()
                if (max(abs(px - x), abs(py - y)) > 3 or self.win.window_from_point(x, y) != self.hwnd or
                        self.win.get_dpi_for_hwnd(self.hwnd) != dpi):
                    return False
                hit = view.call("hit", hwnd=self.hwnd, x=x, y=y, id=row["id"], stamp=self.stamp, timeout=0.5, **extra)
                self.check()
                if hit and hit.get("ok"):
                    if preflight is not None:
                        preflight()
                    return True
                if not hit or hit.get("code") != "HIT_PENDING":
                    # An explicit error, a lost worker or another tab is final.
                    if not (step < 3 and refresh_field and hit and hit.get("ok") is False and not hit.get("code")):
                        return False
            return False
        _checked(mouse_action("move" if hover else "click", x, y, mode="fast", expected_hwnd=self.hwnd,
                              before_click=still_under_cursor,
                              marker_label=label, marker_bounds=tuple(row["rect"]), show_marker=True,
                              adapters=self.ad, gate=self.gate))
        if hover:
            px, py = self.win.get_cursor_pos()
            if max(abs(px - x), abs(py - y)) > 3 or not still_under_cursor():
                raise Interrupted("TARGET_CHANGED", "Could not confirm the control under the cursor.")
        self.completed.append(label)

    def field(self, row, value=None):
        deadline = self.clock.monotonic() + 0.35
        digest = hashlib.sha256(value.encode()).hexdigest()[:16] if value is not None else None
        while True:
            self.check()
            if self.stamp is not None:
                info = view.call("field", hwnd=self.hwnd, stamp=self.stamp, id=row["id"],
                                 readback=True, timeout=0.4) or {}
                if not info.get("ok"):
                    info = {}
            else:
                info = get_focused_element_safe(self.ad) or {}
            self.check()
            if info.get("is_password"):
                raise Interrupted("PROTECTED_TARGET", "Protected field.")
            if info.get("runtime_id") == row["id"] and info.get("control_type") in (50003, 50004):
                if digest is None or (info.get("value_hash") == digest and info.get("value_len") == len(value)):
                    return info
            if self.clock.monotonic() >= deadline:
                raise Interrupted("FOCUS_UNCONFIRMED" if digest is None else "UNKNOWN_OUTCOME",
                                  "Could not verify the focused field or its text. No submit.")
            self.clock.sleep(0.02)


def guarded(flow, request_id, payload, run):
    """Reserve a command before focusing, and keep one writer through verification."""
    g = flow.gate
    decision = g.authorize("jarvis")
    if not decision.allowed:
        return {"ok": False, "blocked": True, "code": decision.code.value, "detail": decision.reason}
    with g.acquire_writer(timeout_s=0.5) as got:
        if not got:
            return {"ok": False, "code": "OWNER_BUSY", "blocked": True}
        state, _ = g.check_idempotency(request_id, payload=payload)
        if state:
            return {"ok": False, "code": "INVALID_INPUT" if state == "mismatch" else "UNKNOWN_OUTCOME",
                    "duplicate_blocked": True}
        g.record_idempotency(request_id, {"ok": False, "code": "UNKNOWN_OUTCOME"}, payload=payload)
        # Track pointer drift during a potentially slow UIA walk. A user moving
        # the mouse between two separate commands is normal.
        g.record_emitted_cursor(*flow.win.get_cursor_pos())
        try:
            result = run()
        except Interrupted as exc:
            result = {"ok": False, "code": exc.code, "detail": exc.reason, "stage": flow.stage,
                      "verified": False}
        result["browser"] = flow.browser
        g.record_idempotency(request_id, result, payload=payload)
        return result
