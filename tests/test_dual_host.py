"""Regression tests use process-local fakes and isolated state files."""
import json
import os
import time
from unittest.mock import patch

from pc_brain import config, input_control, quick_commands, smart_actions
from pc_brain.gate import GateService
from test_phase1_security import _env_fixture


def test_jarvis_routes_and_denies(tmp_path, monkeypatch):
    g, ad, w, _, inp, launcher, _ = _env_fixture(tmp_path, monkeypatch)
    def run(text, **opts):
        return quick_commands.run_command(text, adapters=ad, gate=g, **opts)
    assert run("open calculator", dry_run=True)["alias"] == "calc"
    assert not launcher.calls
    assert run("open notepad")["ok"]
    assert len(launcher.calls) == 1
    for text in ("open cmd", "open powershell", "open notepad && start calc", "resume", "open file:///c:/app.exe"):
        assert run(text)["ok"] is False
    assert len(launcher.calls) == 1
    assert run("open https://example.org/Case?A=B", dry_run=True)["url"].endswith("/Case?A=B")
    assert run("settings")["ok"]
    assert run("help")["apps"]
    assert run("status")["paused"] is False
    g.emergency_stop("from_second_client")
    assert run("open notepad")["blocked"]
    assert len(launcher.calls) == 1


def test_latch_requires_live_recent_heartbeat(tmp_path, monkeypatch):
    g, *_ = _env_fixture(tmp_path, monkeypatch)
    path = config.get_skydive_state_path()
    for pid, updated in [(None, time.time()), (0, time.time()), (os.getpid(), None),
                         (os.getpid(), time.time()-12), (os.getpid(), float("nan"))]:
        path.write_text(json.dumps({"paused": False, "watcher_pid": pid, "updated_at": updated}))
        assert g.get_effective_pause()[0]


def test_no_text_after_focus_change_and_no_reserved_hotkeys(tmp_path, monkeypatch):
    g, ad, w, _, inp, _, _ = _env_fixture(tmp_path, monkeypatch)
    for combo in ("ctrl+alt+x", "alt+control+space"):
        assert input_control.send_hotkey(combo, adapters=ad, gate=g)["blocked"]
    assert not inp.events
    def switch(event):
        if event[0] == "vk" and event[2]:
            w.fg = 2002
    inp.on_event = switch
    result = smart_actions.smart_action(preset="find", type_text="sample", adapters=ad, gate=g)
    assert result["code"] == "TARGET_CHANGED"
    assert not any(event[0] == "char" for event in inp.events)


def test_compound_action_owns_writer_across_steps(tmp_path, monkeypatch):
    g, ad, w, _, inp, _, _ = _env_fixture(tmp_path, monkeypatch)
    other = GateService()
    import threading
    checks = []
    def competing_writer():
        with other.acquire_writer(timeout_s=0.05) as got:
            checks.append(got)
    def between_steps(duration):
        if duration == 0.05:
            thread = threading.Thread(target=competing_writer)
            thread.start()
            thread.join(timeout=1)
    ad.clock.sleep = between_steps
    assert smart_actions.smart_action(preset="find", type_text="sample", adapters=ad, gate=g)["ok"]
    assert checks == [False]


def test_utf16_pair_sent_together_and_partial_failure_is_reported():
    adapter = input_control.RealSendInputAdapter(None)
    with patch.object(input_control, "_user32") as api:
        api.return_value.SendInput.return_value = 4
        assert adapter.send_unicode_char(chr(0x1F680)) == 4
        events = api.return_value.SendInput.call_args.args[1]
        assert [e.ki.wScan for e in events] == [0xD83D, 0xD83D, 0xDE80, 0xDE80]
        api.return_value.SendInput.return_value = 1
        assert adapter.send_unicode_char("A") == 0


def test_composer_uses_layout_keys_and_releases_shift(tmp_path, monkeypatch):
    import hashlib
    g, ad, w, cap, inp, _, _ = _env_fixture(tmp_path, monkeypatch)
    w.get_window_process_name = lambda pid: "Antigravity.exe"
    w.printable_keys = lambda hwnd, text: {"A": (16, 65), "b": (66,)}
    pending = True

    def info():
        nonlocal pending
        value = "Ab" if ("vk", 66, True) in inp.events else ""
        if value and pending:
            value, pending = "A", False
        return {"name": "Message input", "control_type": 50003, "runtime_id": "1.2",
                "value_hash": hashlib.sha256(value.encode()).hexdigest()[:16], "value_len": len(value)}

    w.get_focused_element_info = info
    assert not input_control.type_unicode_text("Ab", press_enter=True, adapters=ad, gate=g)["ok"]
    assert not inp.events
    result = input_control.type_unicode_text("Ab", adapters=ad, gate=g)
    assert result["verified"] and not cap.calls
    assert inp.events == [("vk", 16, False), ("vk", 65, False), ("vk", 65, True),
                          ("vk", 16, True), ("vk", 66, False), ("vk", 66, True)]
    inp.events.clear()
    inp.on_event = lambda e: setattr(w, "fg", 2002)
    assert not input_control.type_unicode_text("Ab", adapters=ad, gate=g)["ok"]
    assert inp.events == [("vk", 16, False), ("vk", 16, True)]


def test_composer_keys_do_not_apply_to_another_app_or_field(tmp_path, monkeypatch):
    g, ad, w, _, inp, _, _ = _env_fixture(tmp_path, monkeypatch)
    field = {"name": "Message input", "control_type": 50003, "runtime_id": "1.2"}
    w.get_focused_element_info = lambda: field
    w.printable_keys = lambda *a: (_ for _ in ()).throw(AssertionError("wrong editor"))
    assert input_control.type_unicode_text("x", adapters=ad, gate=g)["ok"]
    w.get_window_process_name = lambda pid: "Antigravity.exe"
    field["name"] = "Search"
    assert input_control.type_unicode_text("y", adapters=ad, gate=g)["ok"]
    assert inp.events == [("char", "x"), ("char", "y")]


def test_retry_does_not_launch_twice_or_accept_a_changed_request(tmp_path, monkeypatch):
    g, ad, _, _, _, launcher, _ = _env_fixture(tmp_path, monkeypatch)
    opts = dict(gate=g, adapters=ad, request_id="launch-1")
    assert quick_commands.run_command("open notepad", **opts)["ok"]
    assert quick_commands.run_command("open notepad", **opts)["duplicate_blocked"]
    assert quick_commands.run_command("open calculator", **opts)["detail"] == "request_id_payload_mismatch"
    assert len(launcher.calls) == 1
    preview = quick_commands.run_command("google test words", dry_run=True)
    assert preview["plan"][-1] == "verify_results" and "url" not in preview
