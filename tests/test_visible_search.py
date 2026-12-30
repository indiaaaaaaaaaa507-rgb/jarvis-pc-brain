"""Exercise the entire guarded flow with an isolated browser model, no desktop I/O."""
import hashlib
from urllib.parse import quote_plus

import pytest
from pc_brain.smart_actions import smart_action

from pc_brain import input_control, quick_commands, search_apps, tasks, visible_search
from test_phase1_security import _env_fixture


@pytest.mark.parametrize("command,site,term,target", [
    ("Brave mein YouTube pe new songs search karo", "youtube", "new songs", "brave"),
    ("ब्रेव में यूट्यूब पर नए गाने सर्च करो", "youtube", "नए गाने", "brave"),
    ("youtube new songs in Brave", "youtube", "new songs", "brave"),
    ("search new songs on YouTube in Brave", "youtube", "new songs", "brave"),
    ("Google search for windows in Edge", "google", "windows", "edge"),
    ("google monsoon in India", "google", "monsoon in India", ""),
    ("youtube search new songs", "youtube", "new songs", ""),
    ("search youtube for cats", "youtube", "cats", ""),
])
def test_search_phrases(command, site, term, target):
    assert tasks.parse(command) == tasks.Intent(site, term, target)
    plan = quick_commands.run_command(command, dry_run=True)
    assert plan["browser"] == (target or "auto")
    assert plan["plan"][-1] == "verify_results" and "url" not in plan


def row(role, name, uid, x, y, selected=False):
    return dict(role=role, name=name, id=uid, enabled=True, aid="", selected=selected,
                rect=[x - 40, y - 10, 80, 20])


class Browser:
    def __init__(self, tmp_path, monkeypatch):
        self.g, self.ad, self.w, self.cap, self.inp, self.launch, self.clock = _env_fixture(tmp_path, monkeypatch)
        self.w.get_window_process_name = lambda pid: "brave.exe" if pid == 42 else "chrome.exe"
        self.w.titles[1001] = "YouTube - Brave"
        self.w.get_focused_element_info = self.focused
        self.inp.on_event = self.input
        self.rows = [row("TabItem", "Meet", "a", 65, 22),
                     row("TabItem", "YouTube", "b", 205, 22, True),
                     row("Edit", "Search", "field", 402, 139)]
        self.site = "youtube"
        self.title = "YouTube"
        self.address = "https://www.youtube.com/"
        self.focus = ""
        self.value = "old term"
        self.replace = False
        self.hits = []
        self.submit_count = 0
        self.block = ""
        self.calls = []
        monkeypatch.setattr(visible_search.view, "call", self.probe)

    def focused(self):
        return {"runtime_id": self.focus, "control_type": 50004, "value_len": len(self.value),
                "value_hash": hashlib.sha256(self.value.encode()).hexdigest()[:16],
                "is_password": self.block == "password"}

    def probe(self, op, **kwargs):
        self.calls.append(op)
        if op == "hit":
            self.hits.append(kwargs["id"])
            return {"ok": self.block != "stale"}
        assert op == "browser" and kwargs["hwnd"] == 1001
        return dict(ok=True, rows=self.rows, title=self.title, address=self.address)

    def input(self, event):
        if event[0:2] == ("mouse", 4):
            if self.hits[-1] == "b":
                self.rows[0]["selected"], self.rows[1]["selected"] = False, True
                self.address = "https://www.youtube.com/"
                self.title = "YouTube"
            elif self.hits[-1] == "new":
                self.rows[0]["selected"] = False
                self.rows.extend([row("TabItem", "New Tab", "c", 300, 22, True),
                                  row("Address", "Address and search bar", "address", 250, 70)])
                self.address, self.title = "", "New Tab"
            else:
                self.focus = "other" if self.block == "focus" else self.hits[-1]
                if self.block == "switched_on_click":
                    self.rows[0]["selected"], self.rows[1]["selected"] = True, False
                if self.block == "navigated_on_click":
                    self.address = "https://example.org/"
        if event == ("vk", 65, False):
            self.replace = True
        if event[0] == "char":
            self.value = ("" if self.replace else self.value) + event[1]
            self.replace = False
            if self.block == "partial":
                self.value += "?"
            if self.block == "takeover":
                self.w.cursor = (1, 1)
            if self.block == "edit":
                self.focus = "other"
            if self.block == "pause":
                self.g.stop_token.trigger("test")
            if self.block == "tab":
                self.rows[0]["selected"], self.rows[1]["selected"] = True, False
        if event == ("vk", 13, False):
            if self.focus == "address":
                self.address, self.title = self.value, "YouTube"
                return
            self.submit_count += 1
            if self.block == "timeout":
                return
            path = "results?search_query=" if self.site == "youtube" else "search?q="
            self.address = "https://www." + self.site + ".com/" + path + quote_plus(self.value)
            self.title = self.value + (" - YouTube" if self.site == "youtube" else " - Google Search")
            if self.block == "wrong_query":
                self.address += "wrong"

    def run(self, text="Brave mein YouTube pe new songs search karo", **kw):
        return quick_commands.run_command(text, adapters=self.ad, gate=self.g, **kw)


@pytest.fixture
def b(tmp_path, monkeypatch):
    return Browser(tmp_path, monkeypatch)


def test_active_brave_search_does_not_launch_or_capture(b):
    result = b.run(request_id="once")
    assert result["search_verified"] and result["browser"] == "brave"
    assert b.hits == ["field"] and b.value == "new songs"
    assert b.submit_count == 1 and not b.launch.calls and not b.cap.calls
    assert "new songs" not in str(result)
    assert b.inp.events[0][0] == "mouse"
    assert len([e for e in b.inp.events if e[:2] == ("mouse", 0)]) >= 4
    assert b.run(request_id="once")["duplicate_blocked"]
    assert b.submit_count == 1
    assert b.run()["verification_method"] == "already_open"
    assert b.submit_count == 1


@pytest.mark.parametrize("block", ["switched_on_click", "navigated_on_click"])
def test_recheck_tab_and_site_before_selecting_text(b, block):
    b.block = block
    result = b.run()
    assert result["code"] == "TARGET_CHANGED" and result["stage"] == "verify_focus"
    assert b.value == "old term" and not b.submit_count
    assert all(e[0] == "mouse" for e in b.inp.events)


def test_omnibox_must_still_belong_to_created_tab(b):
    b.rows.pop(1)
    b.rows[0]["selected"] = True
    b.rows.append(row("Button", "New Tab", "new", 375, 22))
    b.address = "https://example.org/"
    def switch_tab(event):
        b.input(event)
        if event[0] == "char" and b.focus == "address":
            for item in b.rows:
                item["selected"] = item["id"] == "a"
    b.inp.on_event = switch_tab
    result = b.run()
    assert result["code"] == "TARGET_CHANGED" and result["stage"] == "verify_text"
    assert ("vk", 13, False) not in b.inp.events


@pytest.mark.parametrize("entry", [smart_action, search_apps.open_url])
def test_simple_links_use_visible_route(b, entry):
    result = entry(url="https://www.youtube.com/results?search_query=new+songs", adapters=b.ad, gate=b.g)
    assert result["search_verified"] and b.hits == ["field"] and not b.launch.calls
    assert b.value == "new songs" and b.submit_count == 1


def test_explicit_links_remain_links(b):
    for url in ("https://example.org/", "https://www.youtube.com/watch?v=abc",
                "https://www.google.com/search?q=test&tbm=isch"):
        assert search_apps.open_url(url, browser="brave", dry_run=True, gate=b.g, adapters=b.ad)["url"] == url


def test_inactive_brave_tab_and_unicode(b):
    b.rows[0]["selected"], b.rows[1]["selected"] = True, False
    b.address = "https://meet.google.com/"
    result = search_apps.youtube_search("नए गाने", adapters=b.ad, gate=b.g)
    assert result["search_verified"] and b.value == "नए गाने"
    assert b.hits == ["b", "field"] and not b.launch.calls


def test_new_site_uses_visible_homepage_only(b):
    b.rows.pop(1)
    b.rows[0]["selected"] = True
    b.rows.append(row("Button", "New Tab", "new", 375, 22))
    b.address = "https://example.org/"
    assert b.run()["verified"]
    assert b.hits == ["new", "address", "field"] and not b.launch.calls
    typed = "".join(e[1] for e in b.inp.events if e[0] == "char")
    assert typed == "https://www.youtube.com/new songs"


def test_google_uses_same_flow(b):
    b.site = "google"
    b.address = "https://www.google.co.in/"
    b.rows[2]["role"] = "ComboBox"
    assert b.run("google weather in Brave")["search_verified"]
    assert b.value == "weather" and not b.launch.calls


@pytest.mark.parametrize("block", ["focus", "password", "stale", "partial", "takeover", "edit", "pause", "tab"])
def test_bad_target_or_interruption_never_submits(b, block):
    b.block = block
    assert not b.run()["ok"] and b.submit_count == 0
    if block in ("focus", "password", "stale"):
        assert all(e[0] == "mouse" for e in b.inp.events)
    if block == "stale":
        assert all(e[1] == 0 for e in b.inp.events)
    if block in ("takeover", "edit", "pause"):
        assert b.value == "n"


@pytest.mark.parametrize("block", ["timeout", "wrong_query"])
def test_no_blind_resubmission(b, block):
    b.block = block
    result = b.run()
    assert not result["ok"] and result["code"] == "UNKNOWN_OUTCOME"
    assert result["submit_attempted"] and b.submit_count == 1


@pytest.mark.parametrize("case", ["same_name_tabs", "two_fields", "disabled", "spoof", "wrong_browser"])
def test_ambiguous_or_unsafe_context_refuses_input(b, case):
    if case == "same_name_tabs":
        b.address = "https://example.org"
        b.rows.append(row("TabItem", "YouTube", "c", 360, 22))
    elif case == "two_fields":
        b.rows.append(row("Edit", "Search", "duplicate", 420, 280))
    elif case == "disabled":
        b.rows[2]["enabled"] = False
    elif case == "spoof":
        b.address = "https://youtube.com.example.org/"
    else:
        b.w.get_window_process_name = lambda pid: "chrome.exe"
    assert not b.run()["ok"]
    assert not b.inp.events and not b.launch.calls


def test_fast_cursor_paces_against_clock_and_has_marker(b, monkeypatch):
    markers = []
    monkeypatch.setattr(input_control, "show_target_marker", lambda **kw: markers.append(kw) or {})
    t = b.clock.monotonic()
    result = input_control.mouse_action("move", 580, 100, adapters=b.ad, gate=b.g)
    assert result["mode"] == "fast" and result["move_steps"] > 2
    assert markers[0]["cursor_ms"] >= 500
    assert b.clock.monotonic() - t == pytest.approx(.060)
    assert b.w.cursor == (580, 100)
