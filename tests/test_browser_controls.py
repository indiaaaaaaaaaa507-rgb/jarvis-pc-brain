"""Jarvis UIA browser commands using a private, deterministic model and fake input."""
import json
from unittest.mock import patch

import pytest

from pc_brain import screen_vision, smart_actions, windows_engine
from test_visible_search import Browser, row


class Controls(Browser):
    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        for item in self.rows:
            item["zone"] = "tab" if item["role"] == "TabItem" else "page"
        self.rows.extend([
            dict(row("Address", "Address and search bar", "addr", 300, 75), zone="toolbar"),
            dict(row("Button", "Close", "window-x", 755, 20), zone="toolbar"),
            dict(row("Button", "Next", "button", 240, 200), zone="page"),
            dict(row("Hyperlink", "Getting Started", "link", 120, 355), zone="page"),
            dict(row("TabItem", "Page tab", "not-a-tab", 380, 250, True), zone="page"),
        ])
        self.scopes = []
        self.stamp = 0
        self.try_close = 0
        self.field_checks = 0

    def probe(self, op, **kwargs):
        self.calls.append(op)
        if op == "browser":
            scope = kwargs["scope"]
            self.scopes.append((scope, kwargs["reuse"]))
            if self.block == "unavailable":
                return None
            if self.block == "paused_read":
                self.g.stop_token.trigger("test")
            if self.block == "recycle":
                self.w.pids[1001] = (42, 2000.)
            if self.block == "pointer_drift":
                self.w.cursor = (720, 490)
            active = next(t["id"] for t in self.rows if t["zone"] == "tab" and t["selected"])
            base = dict(ok=True, address=self.address, title=self.title, tab=active)
            if scope == "state":
                assert kwargs["stamp"] == self.stamp
                return base
            self.stamp += 1
            return dict(base, rows=[r.copy() for r in self.rows], stamp=self.stamp,
                        cache_hit=kwargs["reuse"] and self.stamp > 1)
        assert kwargs["stamp"] == self.stamp
        if op == "field":
            if kwargs.get("readback"):
                return {"ok": self.focus == kwargs["id"] and self.block != "password", **self.focused()}
            self.field_checks += 1
            return {"ok": self.focus == kwargs["id"] and self.block != "password" and
                          not (self.block == "lost_field" and self.field_checks > 1)}
        if op == "tab_close":
            self.try_close += 1
            assert kwargs["tab"] == "b"
            if self.block == "missing_close":
                return {"ok": False, "code": "TARGET_NOT_FOUND"}
            return {"ok": True, "row": dict(row("Button", "Close", "tab-x", 233, 21), zone="tab_close")}
        assert op == "hit"
        if kwargs["id"] == "tab-x":
            assert kwargs["closeTab"] == "b"
        self.hits.append(kwargs["id"])
        return {"ok": self.block != "stale"}

    def input(self, event):
        if event[:2] == ("mouse", 4):
            hit = self.hits[-1]
            if hit in ("link", "button"):
                if self.block != "unchanged":
                    self.address += "#next"
                return
            if hit == "tab-x":
                if self.block != "unchanged":
                    self.rows.pop(1)
                    self.rows[0]["selected"] = True
                return
        if event == ("vk", 9, False) and self.block != "unchanged":
            self.rows[0]["selected"], self.rows[1]["selected"] = True, False
        super().input(event)


@pytest.fixture
def b(tmp_path, monkeypatch):
    return Controls(tmp_path, monkeypatch)


@pytest.mark.parametrize("command,action", [
    ("Brave mein browser dikhao", "map"), ("Chrome mein tabs dikhao", "map"),
    ("ब्रेव में टैब दिखाओ", "map"), ("list links page 2 in Edge", "map"),
    ("ब्रेव में यूट्यूब टैब पर जाओ", "switch"), ("Brave mein YouTube tab pe jao", "switch"),
    ("switch to YouTube tab in Chrome", "switch"), ("hover over field Search", "hover"),
    ("close YouTube tab in Brave", "close"), ("Brave mein YouTube tab band karo", "close"),
    ("where is toolbar Back in Edge", "locate"), ("type नए गाने into field Search", "type"),
    ("focus field Search in Google Chrome", "focus"), ("click link Getting Started", "click"),
    ("Brave mein Search box par click karo", "focus"), ("Chrome me Next button pe hover karo", "hover"),
])
def test_plans(b, command, action):
    result = b.run(command, dry_run=True)
    assert result["code"] == "DRY_RUN" and action in result["plan"]
    assert not b.calls and not b.inp.events and not b.cap.calls and not b.launch.calls


def test_compact_map_and_role_aware_lookup(b):
    b.address = "https://example.org/private?t=secret"
    b.value = "secret-query"
    b.rows[0]["name"] = "Meet private-name"
    r = b.run("browser map in Brave")
    assert r["zones"] == {"toolbar": 2, "page": 4, "tab": 2}
    assert r["untrusted"] and len(json.dumps(r)) < 900 and "private" not in str(r).replace("[private]", "")
    assert "secret" not in str(r) and "address" not in r and "rows" not in r
    assert b.run("locate field Search")["rect_px"] == [362, 129, 80, 20]
    assert b.run("list tabs")["count"] == 2
    assert b.run("list toolbar")["count"] == 2
    assert b.run("list fields")["count"] == 1
    assert b.run("list buttons")["count"] == 1
    assert b.run("list links")["cache_hit"]
    assert b.run("locate tab Page tab")["code"] == "TARGET_NOT_FOUND"
    assert all(reuse for _, reuse in b.scopes)
    assert not b.inp.events and not b.cap.calls and not b.launch.calls


def test_paging_only_changes_output_limit(b):
    b.rows.extend(dict(row("Hyperlink", f"Item {i}", f"l{i}", 100, 230+i), zone="page") for i in range(12))
    first = b.run("list links")
    assert len(first["points"]) == 10 and first["truncated"] and first["count"] == 13
    second = b.run("list links page 2")
    assert len(second["points"]) == 3 and "Item 11" in str(second)
    assert not set(first["points"]).intersection(second["points"])


def test_hover_moves_real_input_adapter_without_click(b):
    result = b.run("hover link Getting Started")
    assert result["verification_method"] == "cursor_on_control"
    assert b.w.cursor == (120, 355) and b.hits == ["link"]
    assert len(b.inp.events) >= 4 and all(e[:2] == ("mouse", 0) for e in b.inp.events)
    assert b.scopes == [("map", False)] and not b.cap.calls


def test_switch_named_tab_and_replay(b):
    b.rows[0]["selected"], b.rows[1]["selected"] = True, False
    assert b.run("Brave mein YouTube tab pe jao", request_id="r")["verified"]
    assert b.run("Brave mein YouTube tab pe jao", request_id="r")["duplicate_blocked"]
    assert b.run("switch to tab YouTube")["verification_method"] == "already_selected"
    assert b.hits == ["b"] and not b.cap.calls


@pytest.mark.parametrize("command", ["close tab YouTube in Brave", "close tab", "ctrl+w"])
def test_only_child_of_intended_tab_can_close(b, command):
    assert b.run(command)["verification_method"] == "only_target_tab_removed"
    assert b.rows[0]["name"] == "Meet" and b.rows[0]["selected"]
    assert b.hits == ["tab-x"] and b.try_close == 1
    assert not any(e[0] == "vk" for e in b.inp.events)


@pytest.mark.parametrize("case", ["meeting", "last", "missing_close", "duplicate", "partial_title", "stale", "unchanged"])
def test_close_failure_is_not_retried(b, case):
    b.block = case
    command = "close tab YouTube"
    if case == "meeting":
        command = "close tab Meet"
    elif case == "last":
        b.rows.pop(0)
    elif case == "duplicate":
        b.rows[0]["name"] = "YouTube"
    elif case == "partial_title":
        command = "close tab Tube"
    result = b.run(command)
    assert not result["ok"] and "window-x" not in b.hits
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == (1 if case == "unchanged" else 0)


def test_next_tab_verified_after_keyboard(b):
    assert b.run("next tab in Brave")["verified"]
    assert [e[1] for e in b.inp.events if e[0] == "vk" and not e[2]] == [17, 9]
    b.block = "unchanged"
    assert b.run("previous tab")["code"] == "UNKNOWN_OUTCOME"
    assert b.inp.events.count(("vk", 9, False)) == 2


def test_browser_search_checks_current_page_without_full_scans(b):
    assert b.run("Brave mein YouTube pe new songs search karo")["verified"]
    # Only the first observation is eligible for reuse. This cold fixture has no cached rows.
    assert b.scopes == [("search", True), ("state", False), ("state", False), ("state", False)]
    assert b.field_checks == len("new songs") + 3 and not b.cap.calls


def test_type_hindi_verified_without_submit_or_echo(b):
    b.value = ""
    r = b.run("type नए गाने into field Search in Brave")
    assert r["verification_method"] == "exact_text_no_submit"
    assert b.value == "नए गाने" and b.field_checks == len(b.value)
    assert b.value not in str(r) and b.hits == ["field"] and not b.submit_count
    assert not any(e[0] == "vk" for e in b.inp.events)


def test_hindi_tab_and_type(b):
    assert b.run("ब्रेव में यूट्यूब टैब पर जाओ")["verified"]
    b.value = ""
    assert b.run("ब्रेव में सर्च बॉक्स में नए गाने लिखो")["verified"]
    assert b.value == "नए गाने" and not b.submit_count


@pytest.mark.parametrize("case", ["password", "nonempty", "lost_field", "takeover", "partial", "pause", "navigated_on_click"])
def test_type_interruptions(b, case):
    b.value = "prior" if case == "nonempty" else ""
    b.block = case
    r = b.run("type hello into field Search")
    assert not r["ok"] and not b.submit_count
    if case in ("lost_field", "takeover", "pause"):
        assert b.value == "h"
    if case in ("password", "nonempty", "navigated_on_click"):
        assert not any(e[0] == "char" for e in b.inp.events)


@pytest.mark.parametrize("case", ["disabled", "ambiguous", "unavailable", "paused_read", "recycle", "pointer_drift", "unsafe",
                                  "protected", "off_target", "page_tab", "missing"])
def test_wrong_target_cannot_click(b, case):
    b.block = case
    command = "click button Next"
    if case == "disabled":
        b.rows[5]["enabled"] = False
    elif case == "ambiguous":
        b.rows.append(dict(b.rows[5], id="next2"))
    elif case == "unsafe":
        b.rows[5]["name"] = "Delete"
        command = "click button Delete"
    elif case == "protected":
        b.w.titles[1001] = "Password manager"
    elif case == "off_target":
        b.w.hit_hwnd = 2002
    elif case == "page_tab":
        command = "switch to tab Page tab"
    elif case == "missing":
        command = "click button Close"
    assert not b.run(command)["ok"]
    assert all(e[:2] == ("mouse", 0) for e in b.inp.events)
    assert not b.cap.calls and not b.launch.calls


def test_single_navigation_and_unverified_input(b):
    assert b.run("click link Getting Started")["verified"]
    b.block = "unchanged"
    assert b.run("click button Next")["code"] == "UNKNOWN_OUTCOME"
    assert b.hits == ["link", "button"]


def test_browser_mark_and_scroll_never_fall_back_to_pixels(b):
    with patch.object(screen_vision, "inspect_screen_map", return_value={"ok": True, "elements": []}), \
         patch.object(screen_vision, "ocr_screen", side_effect=AssertionError("OCR not allowed")), \
         patch.object(screen_vision, "screen_diff", side_effect=AssertionError("capture not allowed")) as diff:
        assert not b.run("mark missing in Brave")["ok"]
        assert not screen_vision.find_on_screen("not found", adapters=b.ad, gate=b.g)["count"]
        assert b.run("scroll down")["steps_executed"] == 3
        diff.assert_not_called()
    assert not b.cap.calls


def test_gate_and_wrong_browser(b):
    assert b.run("browser map in Edge")["code"] == "TARGET_NOT_FOUND"
    b.g.stop_token.trigger("pause")
    assert b.run("focus field Search")["blocked"]
    assert not b.calls and not b.inp.events


def test_inactive_tab_hidden_close_revealed_with_hover(b, monkeypatch):
    b.rows[0]["selected"], b.rows[1]["selected"] = True, False
    b.block = "missing_close"
    def reveal(op, **kwargs):
        reply = b.probe(op, **kwargs)
        if op == "hit" and kwargs["id"] == "b":
            b.block = ""
        return reply
    monkeypatch.setattr(windows_engine.view, "call", reveal)
    assert b.run("close tab YouTube")["verified"]
    assert b.try_close == 2 and b.hits == ["b", "tab-x"]
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == 1


def test_toolbar_navigation_does_not_expose_window_close(b):
    b.rows.append(dict(row("Button", "Back", "button", 60, 75), zone="toolbar"))
    assert b.run("locate toolbar Address bar")["ok"]
    assert b.run("click toolbar Close")["code"] == "PERMISSION_REQUIRED"
    assert b.run("click toolbar Back")["verified"]
    assert b.hits == ["button"]


def test_smart_close_uses_same_guarded_flow(b):
    assert not b.run("close tab", dry_run=True)["keys"]
    result = smart_actions.smart_action(preset="close_tab", gate=b.g, adapters=b.ad)
    assert result["verified"] and b.hits == ["tab-x"]


def test_reject_multiline_input_before_parsing(b):
    assert b.run("type a\nb into field Search")["code"] == "INVALID_INPUT"
    assert not b.calls and not b.inp.events


def test_user_can_reposition_between_commands(b):
    assert b.run("hover field Search")["verified"]
    b.w.cursor = (770, 484)
    assert b.run("next tab")["verified"]


def test_physical_screen_positions_include_negative_monitor_coordinates(b):
    b.w.vdesk = (-1920, 0, 3840, 1080)
    b.w.client_rects[1001] = (-1200, 0, 800, 600)
    b.rows[2]["rect"] = [-1100, 105, 400, 40]
    assert b.run("hover field Search")["verified"]
    assert b.w.cursor == (-900, 125) and b.hits == ["field"]


@pytest.mark.parametrize("case", ["second_frame", "never", "takeover", "pause"])
def test_chromium_hit_can_lag_pointer_by_one_frame(b, monkeypatch, case):
    points = []

    def probe(op, **kw):
        if op == "hit":
            points.append((kw["id"], kw["stamp"], kw["x"], kw["y"]))
            if case == "takeover":
                b.w.cursor = (90, 70)
            if case == "pause":
                b.g.stop_token.trigger("pause")
            if len(points) == 1 or case == "never":
                return {"ok": False, "code": "HIT_PENDING"}
        return b.probe(op, **kw)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run()
    assert len(set(points)) == 1
    assert len(points) == {"second_frame": 2, "never": 3, "pause": 1, "takeover": 1}[case]
    assert result["search_verified"] == (case == "second_frame")
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == b.submit_count == int(case == "second_frame")


@pytest.mark.parametrize("problem", ["PAGE_UNAVAILABLE", "ElementNotAvailableException", "COMException"])
def test_browser_startup_transient_reads_only(b, monkeypatch, problem):
    replies = iter([problem, problem])

    def probe(op, **kw):
        if op == "browser" and next(replies, None):
            assert not b.inp.events
            return {"ok": False, "code": problem}
        return b.probe(op, **kw)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    assert b.run()["search_verified"]
    assert b.hits == ["field"] and b.submit_count == 1


def test_only_verified_empty_internal_tab_is_reused(b, monkeypatch):
    b.rows[1]["name"], b.title, b.address, b.value = "New Tab - Memory usage - 40 MB", "New Tab", "", ""
    b.rows[3]["id"] = "address"
    pending = 2

    def probe(op, **kw):
        nonlocal pending
        r = b.probe(op, **kw)
        if op == "browser":
            r["blank"] = not b.address
            if b.address and pending:
                # The address bar changed, but the displayed document is still Brave New Tab.
                r.update(documentUrl=False, title="New Tab")
                pending -= 1
        if op == "hit" and kw["id"] == "field":
            assert pending == 0
        return r

    monkeypatch.setattr(windows_engine.view, "call", probe)
    assert b.run()["search_verified"]
    assert b.hits == ["address", "field"] and b.submit_count == 1
    assert not b.launch.calls and not b.cap.calls


def test_new_tab_title_alone_never_overwrites_address(b):
    b.rows[1]["name"], b.title, b.address = "New Tab", "New Tab", ""
    assert not b.run()["ok"]
    assert not b.inp.events


@pytest.mark.parametrize("switch", [True, False])
def test_replaced_document_after_enter_only_rechecks_original_tab(b, monkeypatch, switch):
    def probe(op, **kw):
        if op == "browser" and kw["scope"] == "state" and b.submit_count:
            if switch:
                b.rows[1]["selected"], b.rows[0]["selected"] = False, True
            return {"ok": False, "code": "ElementNotAvailableException"}
        return b.probe(op, **kw)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run()
    assert result["search_verified"] == (not switch)
    assert b.submit_count == 1


def test_optional_diagnostics_omit_query(b, monkeypatch):
    monkeypatch.setenv("JARVIS_SEARCH_TIMING", "1")
    r = b.run()
    assert set(r["timings_ms"]) == {"locate", "click_focus", "type_submit", "results"}
    assert "new songs" not in str(r)


@pytest.mark.parametrize("command", ["youtube new songs in Brave", "browser map in Brave"])
def test_profile_picker_identified_without_input_or_profile_disclosure(b, monkeypatch, command):
    b.w.titles[1001] = "Brave"
    calls = []

    def probe(op, **kw):
        calls.append(op)
        if op == "browser":
            return {"ok": False, "code": "PAGE_UNAVAILABLE"}
        assert op == "scan" and kw["pid"] == 42 and kw["hwnd"] == 1001
        return {"ok": True, "rows": [{"role": "Text", "name": "Who’s using Brave?"},
                                     {"role": "Group", "name": "Open private-name profile"},
                                     {"role": "Button", "name": "Guest mode"}]}

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run(command)
    assert result["code"] == "PROFILE_REQUIRED" and "private-name" not in str(result)
    assert calls == ["browser", "scan"]
    assert not b.inp.events and not b.cap.calls and not b.launch.calls


def test_blank_startup_frame_is_not_a_profile_picker(b, monkeypatch):
    b.w.titles[1001] = "Brave"
    pending = True

    def probe(op, **kw):
        nonlocal pending
        if op == "scan":
            return {"ok": True, "rows": [{"role": "Text", "name": "Who's using Brave?"}]}
        if pending:
            pending = False
            return {"ok": False, "code": "PAGE_UNAVAILABLE"}
        return b.probe(op, **kw)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    assert b.run()["search_verified"] and b.submit_count == 1


def test_external_app_dialog_stops_browser_input(b, monkeypatch):
    def probe(op, **kw):
        if op == "browser":
            return {"ok": False, "code": "PAGE_UNAVAILABLE"}
        assert op == "scan"
        return {"ok": True, "rows": [{"role": "Window", "name": "Open an external app?"},
                                     {"role": "Button", "name": "Cancel"}]}

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run()
    assert result["code"] == "DIALOG_OPEN" and not result["submit_attempted"]
    assert not b.inp.events and not b.cap.calls


@pytest.mark.parametrize("change", ["reflow", "cursor_outside", "id", "url", "duplicate", "tab"])
def test_loading_field_rechecks_same_target_before_mouse_down(b, monkeypatch, change):
    attempts = 0

    def probe(op, **kw):
        nonlocal attempts
        if op == "hit" and kw["id"] == "field":
            attempts += 1
            if attempts <= 3:
                return {"ok": False, "code": "HIT_PENDING"}
        if op == "browser" and kw["scope"] == "search" and attempts == 3:
            b.rows[2]["rect"][0] += 80 if change == "cursor_outside" else 3
            if change == "id":
                b.rows[2]["id"] = "replaced"
            if change == "url":
                b.address += "watch?v=test"
            if change == "duplicate":
                b.rows.append(dict(b.rows[2], id="second"))
            if change == "tab":
                b.rows[0]["selected"], b.rows[1]["selected"] = True, False
        r = b.probe(op, **kw)
        if op == "browser":
            r["documentUrl"] = True
        return r

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run()
    assert result["search_verified"] == (change == "reflow")
    assert attempts == (4 if change == "reflow" else 3)
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == b.submit_count == int(change == "reflow")


@pytest.mark.parametrize("case", ["button", "missing", "disabled", "distant", "ambiguous",
                                  "wrong_field", "changed", "hit_failed", "large", "timeout"])
def test_youtube_choose_one_submit_method(b, monkeypatch, case):
    button = dict(row("Button", "Search", "submit", 503, 139), zone="page")
    if case != "missing":
        b.rows.append(button)
    if case == "disabled":
        button["enabled"] = False
    if case == "distant":
        button["rect"][1] += 150
    if case == "ambiguous":
        b.rows.append(dict(button, id="submit2"))
    if case == "timeout":
        b.block = "timeout"

    def probe(op, **kw):
        if op == "browser" and kw["scope"] == "map":
            if case == "large":
                return {"ok": False, "code": "VIEW_TOO_LARGE"}
            if case == "wrong_field":
                b.rows[2]["id"] = "replacement"
        if op == "hit" and kw["id"] == "submit":
            if case == "hit_failed":
                return {"ok": False, "code": "HIT_PENDING"}
            if case == "changed":
                b.value = "other"
        result = b.probe(op, **kw)
        if op == "browser":
            result["documentUrl"] = True
            if kw["scope"] == "search":
                result["rows"] = [r for r in result["rows"] if r["role"] != "Button"]
        return result

    def emit(event):
        if event[:2] == ("mouse", 4) and b.hits[-1] == "submit":
            b.input(("vk", 13, False))  # Model the site's navigation on a click.
        else:
            b.input(event)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    b.inp.on_event = emit
    r = b.run()
    blocked = case in ("wrong_field", "changed", "hit_failed")
    use_button = case in ("button", "timeout")
    assert r["search_verified"] == (not blocked and case != "timeout")
    assert b.submit_count == int(not blocked)
    assert b.inp.events.count(("vk", 13, False)) == int(not blocked and not use_button)
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == 1 + int(use_button)
    assert not b.cap.calls


@pytest.mark.parametrize("case", ["success", "refusal", "pause", "takeover", "switched",
                                  "replacement", "protected", "held", "provider_error"])
def test_focus_fallback_stops_on_changed_context(b, monkeypatch, case):
    import win32gui

    b.w.fg = 2002
    monkeypatch.setattr(win32gui, "IsIconic", lambda h: False)
    b.w.find_hwnd_by_title = lambda name: 1001
    calls = []

    def refused(hwnd):
        if case == "switched":
            b.w.fg = 3003
        if case == "takeover":
            b.w.cursor = (456, 131)
        if case == "replacement":
            b.w.pids[1001] = (42, 1001.0)
        if case == "held":
            b.w.get_async_key_states = lambda keys: {0x11: True}
        if case == "protected":
            b.w.titles[2002] = "Bitwarden Password Vault"
        raise OSError("not foreground")

    def request(hwnd, pid, safe):
        assert hwnd == 1001 and pid == 42
        if case == "provider_error":
            raise OSError("unavailable")
        if case == "pause":
            b.g.stop_token.trigger("paused")
        if safe():
            calls.append(hwnd)
            if case == "success":
                b.w.fg = hwnd

    monkeypatch.setattr(win32gui, "SetForegroundWindow", refused)
    b.w.focus_window_root = request
    result = b.run()
    assert result["search_verified"] == (case == "success")
    assert calls == ([1001] if case in ("success", "refusal") else [])
    assert not b.cap.calls
    if case != "success":
        assert not b.inp.events and b.submit_count == 0


@pytest.mark.parametrize("state", ["closed", "running", "wrong_pid", "unspecified"])
def test_closed_browser_starts_once_only_when_explicit(b, monkeypatch, state):
    from pc_brain.config import APP_REGISTRY
    monkeypatch.setitem(APP_REGISTRY, "brave", "brave.exe")
    b.w.fg = 2002
    b.w.get_window_process_name = lambda pid: "brave.exe" if pid == 42 else "editor.exe"
    b.w.find_hwnd_by_title = lambda name: 1001 if b.launch.calls else None
    b.w.app_running = lambda exe: state == "running"

    def open_brave(argv):
        b.launch.calls.append(argv)
        b.w.fg = 1001
        return 55 if state == "wrong_pid" else 42

    b.launch.popen = open_brave
    r = b.run("youtube new songs" if state == "unspecified" else "youtube new songs in Brave")
    assert r["search_verified"] == (state == "closed")
    assert b.launch.calls == ([["brave.exe"]] if state in ("closed", "wrong_pid") else [])
    if state != "closed":
        assert not b.inp.events


def test_youtube_search_button_fast_path_skips_map_scan(b, monkeypatch):
    button = dict(row("Button", "Search", "submit", 503, 139), zone="page")
    b.rows.append(button)

    def probe(op, **kw):
        result = b.probe(op, **kw)
        if op == "browser":
            result["documentUrl"] = True
            result["searchButtons"] = True
        return result

    def emit(event):
        if event[:2] == ("mouse", 4) and b.hits[-1] == "submit":
            b.input(("vk", 13, False))
        else:
            b.input(event)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    b.inp.on_event = emit
    r = b.run()
    assert r["search_verified"] and b.submit_count == 1
    assert not any(scope == "map" for scope, _ in b.scopes)
    assert b.hits == ["field", "submit"]
    assert ("vk", 13, False) not in b.inp.events


def test_external_app_dialog_with_tabs_still_blocks(b, monkeypatch):
    def probe(op, **kw):
        if op == "browser":
            return {"ok": False, "code": "PAGE_UNAVAILABLE"}
        assert op == "scan"
        return {"ok": True, "rows": [{"role": "TabItem", "name": "YouTube"},
                                     {"role": "Window", "name": "Open ChatGPT?"},
                                     {"role": "Button", "name": "Cancel"}]}

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = b.run()
    assert result["code"] == "DIALOG_OPEN" and not result["submit_attempted"]
    assert not b.inp.events and not b.cap.calls


def test_field_commands_use_narrow_search_scope(b):
    b.value = ""
    assert b.run("locate field Search")["ok"]
    assert b.run("focus field Search")["verified"]
    assert b.run("type hello into field Search")["verified"]
    assert all(scope in ("search", "state") for scope, _ in b.scopes)
    assert any(scope == "search" for scope, _ in b.scopes)


def test_restore_pages_bubble_does_not_make_browser_ambiguous():
    from pc_brain.adapters import choose_window
    assert choose_window("brave", [(1, "Restore pages?", "brave.exe"),
                                   (2, "YouTube - Brave", "brave.exe")]) == 2
    assert choose_window("brave", [(1, "YouTube - Brave", "brave.exe"),
                                   (2, "GitHub - Brave", "brave.exe")]) is None


def test_view_worker_reconnects_once_on_broken_pipe_only(monkeypatch, tmp_path):
    import queue
    exe = tmp_path / "fake.exe"
    exe.write_bytes(b"x")
    monkeypatch.setattr(windows_engine, "EXE", exe)
    for role in ("view", "input"):
        w = windows_engine.Worker(role)
        connects = 0

        class BrokenStream:
            def write(self, data):
                raise OSError("pipe closed")
            def close(self):
                pass

        class GoodStream:
            def write(self, data):
                return len(data)
            def close(self):
                pass

        def connect():
            nonlocal connects
            connects += 1
            w.stream = BrokenStream() if connects == 1 else GoodStream()
            w.responses = queue.SimpleQueue()
            if connects > 1:
                w.responses.put({"ok": True, "role": role})
            w.pending = type("E", (), {"set": lambda self: None})()

        monkeypatch.setattr(w, "_connect", connect)
        w.stream = BrokenStream()
        w.responses = queue.SimpleQueue()
        w.pending = type("E", (), {"set": lambda self: None})()
        connects = 1
        res = w.call("ping" if role == "view" else "emit")
        if role == "view":
            assert res == {"ok": True, "role": "view"} and connects == 2
        else:
            assert res is None and connects == 1


def test_youtube_search_button_reflow_rechecks_same_target(b, monkeypatch):
    button = dict(row("Button", "Search", "submit", 503, 139), zone="page")
    b.rows.append(button)
    attempts = 0

    def probe(op, **kw):
        nonlocal attempts
        if op == "hit" and kw["id"] == "submit":
            attempts += 1
            if attempts <= 3:
                return {"ok": False, "code": "HIT_PENDING"}
        if op == "browser" and kw["scope"] == "search" and attempts == 3:
            button["rect"][0] += 3
        result = b.probe(op, **kw)
        if op == "browser":
            result["documentUrl"] = True
            result["searchButtons"] = True
        return result

    def emit(event):
        if event[:2] == ("mouse", 4) and b.hits[-1] == "submit":
            b.input(("vk", 13, False))
        else:
            b.input(event)

    monkeypatch.setattr(windows_engine.view, "call", probe)
    b.inp.on_event = emit
    r = b.run()
    assert r["search_verified"] and attempts == 4 and b.submit_count == 1
    assert ("vk", 13, False) not in b.inp.events

