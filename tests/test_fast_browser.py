"""No desktop actions, microphone, network, screenshots or user databases."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
import pytest

from pc_brain import input_control, memory_db, research, security_guard, smart_actions, tasks, windows_engine
from pc_brain.batch_ledger import checkpoint
from pc_brain.browser_batch import run_batch
from pc_brain.config import get_data_dir
from pc_brain.gate import GateService
from test_browser_controls import Controls
from test_visible_search import row


@pytest.fixture
def b(tmp_path, monkeypatch):
    return Controls(tmp_path, monkeypatch)


def batch(b, *steps, **kw):
    return run_batch(list(steps), adapters=b.ad, gate=b.g, **kw)


def test_single_scan_for_three_lookups(b):
    out = batch(b, "list tabs in Brave", "list fields", "locate field Search")
    assert out["verified"] and out["completed"] == 3 and out["untrusted"]
    assert len(out["observations"]) == 3
    assert b.scopes == [("search", True), ("state", False)]
    assert not b.cap.calls and not b.inp.events
    assert not (get_data_dir() / "browser_runs.sqlite3").exists()
    assert b.run("batch list fields in Brave | locate field Search")["points"]


def test_existing_results_supply_fields_without_rescanning(b):
    b.address = "https://www.youtube.com/results?search_query=new+songs"
    b.title = "new songs - YouTube"
    out = batch(b, "youtube new songs in Brave", "locate field Search")
    assert out["evidence"] == ["already_open", "visible"]
    assert b.scopes == [("search", True), ("state", False)]
    assert not b.inp.events


def test_verified_open_results_can_use_short_lived_read_cache(b, monkeypatch):
    b.address = "https://www.youtube.com/results?search_query=new+songs"
    b.title = "new songs - YouTube"
    b.run("list fields")

    def probe(op, **kw):
        reply = b.probe(op, **kw)
        reply["documentUrl"] = True
        return reply

    monkeypatch.setattr(windows_engine.view, "call", probe)
    out = batch(b, "youtube new songs in Brave", "locate field Search")
    assert out["evidence"] == ["already_open", "visible"]
    assert b.scopes[1:] == [("search", True), ("state", False)]
    assert not b.inp.events


def test_wide_read_after_select_does_not_reuse_the_narrow_tree(b):
    out = batch(b, "tab 2 in Brave", "list buttons")
    assert out["evidence"] == ["already_selected", "visible"]
    assert b.scopes[-2:] == [("map", False), ("state", False)]


def test_reevaluate_for_input_even_when_results_are_open(b):
    b.address = "https://www.youtube.com/results?search_query=new+songs"
    b.title = "new songs - YouTube"
    out = batch(b, "youtube new songs in Brave", "focus field Search")
    assert out["evidence"] == ["already_open", "field_focus"]
    assert b.scopes[:2] == [("search", True), ("search", False)]


@pytest.mark.parametrize("drift", [True, False])
def test_cached_miss_is_refreshed_before_search_input(b, monkeypatch, drift):
    b.run("list tabs")
    def probe(op, **kw):
        reply = b.probe(op, **kw)
        if reply.get("cache_hit"):
            reply["rows"][2]["id"] = "stale"
            if drift:
                b.address = "https://example.org/"
        return reply
    monkeypatch.setattr(windows_engine.view, "call", probe)
    out = b.run("youtube new songs in Brave")
    assert b.scopes[1:3] == [("search", True), ("search", False)]
    if drift:
        assert out["code"] == "TARGET_CHANGED" and not b.inp.events
    else:
        assert out["search_verified"] and b.hits == ["field"]


@pytest.mark.parametrize("invalid", ["open Notepad", "close tab Test", "click button Delete",
                                   "list tabs in Edge", "youtube other", "send hotkey ctrl+a",
                                   "batch list tabs", "\nlist tabs", ""])
def test_validate_entire_plan_before_first_input(b, invalid):
    out = batch(b, "focus field Search in Brave", invalid)
    assert not out["ok"] and not b.inp.events and not b.calls
    assert not batch(b, *(["list tabs"] * 9))["ok"]


def test_verified_draft_once_across_hosts(b):
    b.value = ""
    steps = ["locate field Search in Brave", "type private-draft into field Search"]
    out = batch(b, *steps, request_id="two-hosts")
    assert out["verified"] and out["evidence"] == ["visible", "exact_text_no_submit"]
    assert b.value == "private-draft" and not b.submit_count
    assert b.scopes[:2] == [("search", False), ("search", False)]
    b.g = GateService()
    assert batch(b, *steps, request_id="two-hosts")["code"] == "DUPLICATE_BLOCKED"
    assert batch(b, "hover field Search", request_id="two-hosts")["code"] == "INVALID_INPUT"
    assert len(b.hits) == 1
    path = get_data_dir() / "browser_runs.sqlite3"
    assert b"private-draft" not in path.read_bytes()
    conn = sqlite3.connect(path)
    try:
        assert conn.execute("select state,verified from runs").fetchone() == ("done", 2)
    finally:
        conn.close()


def test_pending_reservation_survives_interruption(b):
    cmd = "focus field Search"
    with pytest.raises(RuntimeError):
        with checkpoint("interrupted", [tasks.parse(cmd)]) as save:
            save("dispatched", 1, 0)
            raise RuntimeError("simulate interrupted process")
    assert batch(b, cmd, request_id="interrupted")["code"] == "DUPLICATE_BLOCKED"
    assert not b.inp.events


def test_batch_never_replays_search_on_later_error(b):
    out = batch(b, "youtube new songs in Brave", "locate link Unknown", request_id="once")
    assert not out["ok"] and out["completed"] == 1 and out["search_verified"]
    assert out["submit_attempted"] and b.submit_count == 1
    assert not batch(b, "youtube new songs in Brave", "locate link Unknown", request_id="once")["ok"]
    assert b.submit_count == 1 and not b.cap.calls


@pytest.mark.parametrize("after_refresh", ["pending", "changed", "never"])
def test_late_hit_only_retries_the_point_before_any_press(b, monkeypatch, after_refresh):
    attempts = 0

    def probe(op, **kw):
        nonlocal attempts
        if op == "hit":
            attempts += 1
            assert not any(e[:2] == ("mouse", 2) for e in b.inp.events)
            if attempts == 4 and after_refresh == "changed":
                return {"ok": False}
            if attempts < 6 or after_refresh == "never":
                return {"ok": False, "code": "HIT_PENDING"}
        r = b.probe(op, **kw)
        if op == "browser":
            r.update(documentUrl=True, searchButtons=True)
        return r

    monkeypatch.setattr(windows_engine.view, "call", probe)
    result = batch(b, "youtube new songs in Brave", "locate field Search")
    assert attempts == (4 if after_refresh == "changed" else 6)
    assert result["search_verified"] == (after_refresh == "pending")
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == b.submit_count == int(after_refresh == "pending")


def test_same_results_in_another_tab_cannot_receive_input(b, monkeypatch):
    def probe(op, **kw):
        value = b.probe(op, **kw)
        if op == "browser" and b.submit_count and kw["scope"] == "state":
            b.rows[0]["selected"], b.rows[1]["selected"] = True, False
        return value
    monkeypatch.setattr(windows_engine.view, "call", probe)
    out = batch(b, "youtube new songs in Brave", "focus field Search")
    assert out["code"] == "TARGET_CHANGED" and out["completed"] == 1
    assert b.submit_count == 1 and b.hits == ["field"]


@pytest.mark.parametrize("suffix", ["|close tab Test", " | ", "|\U000e0067list tabs"])
def test_bad_palette_suffix_cannot_become_a_search_term(b, suffix):
    assert not b.run("batch youtube new songs in Brave" + suffix)["ok"]
    assert not b.inp.events and not b.calls


@pytest.mark.parametrize("case", ["tab", "url", "window", "paused", "pointer"])
def test_batch_stops_on_drift(b, monkeypatch, case):
    def probe(op, **kw):
        r = b.probe(op, **kw)
        if op == "browser" and len(b.scopes) == 1:
            if case == "tab":
                b.rows[0]["selected"], b.rows[1]["selected"] = True, False
            elif case == "url":
                b.address = "https://example.org/"
            elif case == "window":
                b.w.fg = 2002
            elif case == "paused":
                b.g.stop_token.trigger("stop")
            else:
                b.w.cursor = (600, 340)
        return r
    monkeypatch.setattr(windows_engine.view, "call", probe)
    out = batch(b, "list fields", "focus field Search")
    assert not out["ok"] and not out.get("observations") and not b.inp.events


def test_batch_dry_and_paused(b):
    assert batch(b, "focus field Search", dry_run=True)["code"] == "DRY_RUN"
    b.g.stop_token.trigger("paused")
    assert not batch(b, "list fields")["ok"]
    assert not b.calls and not b.inp.events


@pytest.mark.parametrize("cmd", ["tab 2 in Brave", "Brave mein tab 2 pe jao", "ब्रेव में टैब नंबर २ पर जाओ"])
def test_tab_number(b, cmd):
    b.rows[0]["selected"], b.rows[1]["selected"] = True, False
    result = batch(b, cmd, "list tabs")
    assert result["verified"] and b.hits == ["b"]
    assert b.run(cmd)["verification_method"] == "already_selected"
    assert b.run("tab 3 in Brave")["code"] == "TARGET_NOT_FOUND"


@pytest.mark.parametrize("case", ["mute", "pause", "already", "unchanged", "other", "ambiguous", "changed"])
def test_player_semantic_evidence(b, monkeypatch, case):
    b.address = "https://www.youtube.com/watch?v=sample" if case != "other" else "https://example.org/watch"
    state = "Pause (k)" if case == "pause" else "Unmute (m)" if case == "already" else "Mute (m)"
    button = dict(row("Button", state, "media", 600, 401), zone="page")
    b.rows.append(button)
    if case == "ambiguous":
        b.rows.append(dict(button, id="other"))

    def probe(op, **kw):
        r = b.probe(op, **kw)
        if op == "browser":
            r["documentUrl"] = True
        return r

    def emit(e):
        if e[:2] == ("mouse", 4):
            if case == "changed":
                b.address += "X"
            if case != "unchanged":
                button["name"] = "Play (k)" if case == "pause" else "Unmute (m)"

    monkeypatch.setattr(windows_engine.view, "call", probe)
    b.inp.on_event = emit
    r = b.run("Brave mein video roko" if case == "pause" else "mute video in Brave")
    assert r["verified"] == (case in ("pause", "mute", "already"))
    assert sum(e[:2] == ("mouse", 2) for e in b.inp.events) == int(case not in ("other", "ambiguous", "already"))
    assert not b.cap.calls


@pytest.mark.parametrize("value", ["4111 1111 1111 1111", "2345 6789 0124", "otp 456789", "example@okaxis",
                                    "sk-" + "x"*20, "ABCPX1234Z", "Bearer abcdefghijkl", "pa\U000e0067y"])
def test_no_secrets_in_search_draft_or_memory(b, value):
    assert b.run("youtube " + value + " in Brave")["blocked"]
    assert b.run("type " + value + " into field Search")["blocked"]
    assert memory_db.remember("note", value)["blocked"]
    assert input_control.type_unicode_text(value, adapters=b.ad, gate=b.g)["blocked"]
    assert not b.calls and not b.inp.events
    assert value not in security_guard.safe_label(value)


def test_redaction_and_non_matches(b):
    assert not security_guard.sensitive("2345 6789 0125")
    assert not security_guard.sensitive("Order 4111-1111-1111-1112, person@example.org")
    b.rows[2]["name"] = "OTP 654321"
    assert "654321" not in json.dumps(b.run("list fields"))
    b.rows[2]["name"] = "bhugtan"
    assert b.run("focus field bhugtan")["code"] == "PROTECTED_TARGET"


def test_protected_text_stops_before_shortcuts_or_network(b):
    assert b.run("find on page OTP 654321")["blocked"]
    assert b.run("research api_key=testvalue")["blocked"]
    assert smart_actions.smart_action(hotkey="ctrl+f", type_text="OTP 654321",
                                      gate=b.g, adapters=b.ad)["blocked"]
    assert not b.inp.events and not b.calls
    assert research.link("https://example.org/?password=private") is None


def test_isolated_research_worker_boots_without_network():
    # Google-only with the cooldown active skips all providers.
    reply = subprocess.run([sys.executable, "-I", research.__file__],
                           input=b'["offline", null, true, true]', capture_output=True, timeout=8, check=True)
    assert json.loads(reply.stdout)["code"] == "NO_EVIDENCE"


def test_fast_paths_clamped():
    points = input_control.build_motion_path(1100, 100, -260, 100, target_size=18)
    assert all(-260 <= x <= 1100 and y == 100 for x, y in points)
    assert points[-1] == (-260, 100)
    pts = input_control.build_motion_path(0, 0, 800, 800, target_size=12)
    assert all(abs(x-y)/2**.5 <= 5 for x, y in pts)


def test_memory_vocabulary_keeps_project_and_exact_key(tmp_path):
    db = tmp_path / "memory.db"
    for project in ("one", "two"):
        memory_db.remember("encoding", "FFmpeg h264_nvenc benchmark", db_path=db, project_id=project)
        memory_db.remember("slides", "PowerPoint deck", db_path=db, project_id=project)
    def lookup(q):
        return memory_db.recall(q, db_path=db, project_id="one")
    assert [r["key"] for r in lookup("video export speedup")] == ["encoding"]
    assert [r["key"] for r in lookup("स्लाइड")] == ["slides"]
    assert not lookup("presentation unknownproject")
    assert lookup("slides")[0]["key"] == "slides"
    assert all(r["project_id"] == "one" for r in lookup("presentation"))
    assert lookup('"+***') == []
