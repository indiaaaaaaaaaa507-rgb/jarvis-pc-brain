"""Isolated tests for closed-loop upgrades: coords/DPI, motion modes, elevation/Skydive guards,
physical-input handoff, keyboard pacing/verification, smart_scroll, clipboard lifecycle, overlay bridge."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pc_brain import coords, input_control, overlay_bridge, pc_context, screen_vision
from pc_brain.adapters import AdapterBundle
from pc_brain.gate import reset_gate_for_tests
from pc_brain.models import ActionStatus, Element, ErrorCode, Observation
from test_phase1_security import FakeCapture, FakeClock, FakeInput, FakeLauncher, FakeWin32


class RichWin32(FakeWin32):
    def __init__(self) -> None:
        super().__init__()
        self.elevated: set[int] = set()
        self.monitors = [
            coords.MonitorGeometry(index=0, x=0, y=0, width=1920, height=1080, dpi=120, is_primary=True, name="DISPLAY1"),
            coords.MonitorGeometry(index=1, x=-1920, y=0, width=1920, height=1080, dpi=144, is_primary=False, name="DISPLAY2"),
        ]
        self.vdesk = (-1920, 0, 3840, 1080)
        self.keys_down: dict[int, bool] = {}
        self.scroll_states: list[dict | None] = []
        self.scroll_idx = 0
        self.focus_infos: list[dict | None] = []
        self.focus_idx = 0

    def get_monitors(self):
        return list(self.monitors)

    def is_window_elevated(self, hwnd: int) -> bool:
        return hwnd in self.elevated

    def get_async_key_states(self, vks):
        return {vk: bool(self.keys_down.get(vk, False)) for vk in vks}

    def get_scroll_state(self, hwnd: int):
        if not self.scroll_states:
            return None
        val = self.scroll_states[min(self.scroll_idx, len(self.scroll_states) - 1)]
        self.scroll_idx += 1
        return val

    def get_focused_element_info(self):
        if not self.focus_infos:
            return None
        val = self.focus_infos[min(self.focus_idx, len(self.focus_infos) - 1)]
        self.focus_idx += 1
        return val


def _rich_env(tmp_path: Path, monkeypatch, on_event=None):
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    monkeypatch.setenv("PC_BRAIN_DISABLE_OVERLAY_BRIDGE", "1")
    sky = tmp_path / "sky"
    sky.mkdir(parents=True, exist_ok=True)
    (sky / "state.json").write_text(
        json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False, "pause_reason": ""}),
        encoding="utf-8",
    )
    g = reset_gate_for_tests()
    w = RichWin32()
    # Keep default dummy pid distinct from watcher_pid (os.getpid())
    w.pids[1001] = (4242, 1000.0)
    w.pids[2002] = (5252, 2000.0)
    cap = FakeCapture()
    inp = FakeInput(on_event=on_event, win32=w)
    lnch = FakeLauncher()
    clk = FakeClock()
    ad = AdapterBundle(clock=clk, win32=w, capture=cap, launcher=lnch, input_backend=inp)
    return g, ad, w, cap, inp, lnch, clk


def test_multi_monitor_mixed_dpi_coords() -> None:
    m1 = coords.MonitorGeometry(0, 0, 0, 1920, 1080, dpi=120, is_primary=True)
    m2 = coords.MonitorGeometry(1, -1920, 0, 1920, 1080, dpi=144, is_primary=False)
    m3 = coords.MonitorGeometry(2, 1920, 0, 2560, 1440, dpi=168, is_primary=False)
    mons = [m1, m2, m3]
    vdesk = coords.virtual_desktop_from_monitors(mons)
    assert vdesk == (-1920, 0, 6400, 1440)
    assert coords.find_monitor_for_point(-100, 50, mons) == m2
    assert coords.find_monitor_for_point(2500, 400, mons) == m3
    assert coords.find_monitor_for_rect((-1800, 100, 500, 400), mons) == m2

    # Roundtrip physical <-> normalized across negative coordinates
    nx, ny = coords.physical_to_normalized(-1620, 300, vdesk)
    rx, ry = coords.normalized_to_physical(nx, ny, vdesk)
    assert abs(rx - (-1620)) <= 1 and abs(ry - 300) <= 1

    # Roundtrip physical <-> logical mixed DPI
    lx, ly = coords.physical_to_logical(-1620, 300, m2)
    assert (lx, ly) == (200.0, 200.0)
    assert coords.logical_to_physical(lx, ly, m2) == (-1620, 300)
    assert coords.screen_to_client(*coords.client_to_screen(40, 55, (-1920, 10, 800, 600)), (-1920, 10, 800, 600)) == (40, 55)


def test_human_mouse_modes_and_smooth_scroll(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    fast = input_control.build_motion_path(0, 0, 600, 400, mode="fast", bounds=(0, 0, 800, 600))
    bal = input_control.build_motion_path(0, 0, 600, 400, mode="balanced", bounds=(0, 0, 800, 600))
    delib = input_control.build_motion_path(0, 0, 600, 400, mode="deliberate", bounds=(0, 0, 800, 600))
    assert len(fast) < len(bal) < len(delib)
    assert fast[-1] == bal[-1] == delib[-1] == (600, 400)
    assert all(0 <= px < 800 and 0 <= py < 600 for px, py in delib)

    # Smooth click moves visibly, clicks once, verifies release, and populates closed-loop phases.
    w.cursor = (20, 20)
    r = input_control.mouse_action("click", 420, 300, mode="balanced", adapters=ad, gate=g)
    assert r["ok"] is True and r["action_status"] == ActionStatus.VERIFIED.value
    assert r["phases"] == ["observe", "locate", "safety_check", "act", "reobserve", "verify"]
    assert r["move_steps"] >= 8 and r["released_all"] is True
    assert r["monitor"] == 0 and r["dpi"] == 120

    # Smooth wheel scroll splits delta=-360 into 3 chunks of -120.
    inp.events.clear()
    rs = input_control.mouse_action("scroll", 420, 300, delta=-360, mode="fast", adapters=ad, gate=g)
    wheels = [e for e in inp.events if e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_WHEEL]
    assert rs["ok"] is True and len(wheels) == 3
    assert all(e[4] == -120 for e in wheels)


def test_elevated_and_skydive_self_approval_guards(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    # 1. Elevated (UIPI) window blocked before ANY input event
    w.elevated.add(1001)
    assert input_control.mouse_action("click", 50, 50, adapters=ad, gate=g)["code"] == ErrorCode.ELEVATED_TARGET.value
    assert input_control.send_hotkey("ctrl+a", adapters=ad, gate=g)["code"] == ErrorCode.ELEVATED_TARGET.value
    assert input_control.type_unicode_text("hi", adapters=ad, gate=g)["code"] == ErrorCode.ELEVATED_TARGET.value
    assert input_control.smart_scroll("down", adapters=ad, gate=g)["code"] == ErrorCode.ELEVATED_TARGET.value
    assert inp.events == []

    # 2. Skydive overlay / ConfirmDialog PID blocked so model can never self-approve!
    w.elevated.clear()
    w.pids[1001] = (os.getpid(), 1000.0)
    rb = input_control.mouse_action("click", 50, 50, adapters=ad, gate=g)
    assert rb["blocked"] is True and rb["action_status"] == ActionStatus.BLOCKED.value
    assert rb["reason"] == "skydive_overlay_protected"
    assert inp.events == []


def test_physical_key_handoff_and_release_tracking(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)

    def on_hk(ev):
        # User taps Shift physically after Ctrl is held down
        if ev[0] == "vk" and ev[1] == 0x11 and not ev[2]:
            w.keys_down[0x10] = True

    inp.on_event = on_hk
    res = input_control.send_hotkey("ctrl+alt+s", adapters=ad, gate=g)
    assert res["blocked"] is True and res["action_status"] == ActionStatus.PHYSICAL_INPUT.value
    assert res["released_all"] is True and res["release_errors"] == 0
    downs = [e[1] for e in inp.events if e[0] == "vk" and not e[2]]
    ups = [e[1] for e in inp.events if e[0] == "vk" and e[2]]
    assert set(downs) == set(ups) and downs == [0x11]

    # Verify release error is reported honestly instead of pretending released_all=True.
    w.keys_down.clear()
    class BadReleaseInput(FakeInput):
        def send_vk(self, vk: int, keyup: bool = False) -> int:
            return 0 if keyup else 1
    ad_bad = AdapterBundle(clock=clk, win32=w, capture=cap, launcher=lnch, input_backend=BadReleaseInput())
    rr = input_control.send_hotkey("ctrl+s", adapters=ad_bad, gate=g)
    assert rr["released_all"] is False and rr["release_errors"] >= 1


def test_keyboard_unicode_crlf_pacing_and_uia_verification(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    w.focus_infos = [
        {"name": "Body", "role": "edit", "is_password": False, "value_len": 0, "value_hash": "aaa"},
        {"name": "Body", "role": "edit", "is_password": False, "value_len": 11,
         "value_hash": hashlib.sha256("नमस्ते\nOK\t!".encode()).hexdigest()[:16]},
    ]
    t_before = clk.monotonic()
    r = input_control.type_unicode_text("नमस्ते\r\nOK\t!", mode="deliberate", adapters=ad, gate=g)
    assert r["ok"] is True
    assert r["action_status"] == ActionStatus.VERIFIED.value
    assert r["verified"] is True and r["verification_method"] == "uia_exact_text"
    chars = [e[1] for e in inp.events if e[0] == "char"]
    assert "\r" not in chars and "\n" in chars and "\t" in chars
    assert clk.monotonic() > t_before  # pacing applied!

    # If UIA value does NOT change, report honest executed (not verified).
    w.focus_infos = [
        {"name": "Body", "role": "edit", "is_password": False, "value_len": 5, "value_hash": "same"},
        {"name": "Body", "role": "edit", "is_password": False, "value_len": 5, "value_hash": "same"},
    ]
    w.focus_idx = 0
    r2 = input_control.type_unicode_text("abc", mode="fast", adapters=ad, gate=g)
    assert r2["ok"] is True and r2["verified"] is False
    assert r2["action_status"] == ActionStatus.EXECUTED.value
    assert r2["verification_method"] == "uia_value_unchanged"


def test_smart_scroll_uia_first_and_visual_fallback(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    # 1. Already at bottom -> 0 wheel events, 0 screenshot captures!
    w.scroll_states = [{"source": "uia_scroll_pattern", "vertically_scrollable": True, "vertical_percent": 100.0, "vertical_view_size": 25.0}]
    r_end = input_control.smart_scroll("down", amount=4, adapters=ad, gate=g)
    assert r_end["ok"] is True and r_end["code"] == ErrorCode.END_OF_CONTENT.value
    assert r_end["steps_executed"] == 0 and r_end["at_end"] is True and r_end["end_reason"] == "at_bottom"
    assert cap.calls == [] and inp.events == []

    # 2. Progresses 20 -> 60 -> 100 -> stops cleanly at bottom with 0 captures!
    w.scroll_states = [
        {"source": "uia_scroll_pattern", "vertically_scrollable": True, "vertical_percent": 20.0, "vertical_view_size": 25.0},
        {"source": "uia_scroll_pattern", "vertically_scrollable": True, "vertical_percent": 60.0, "vertical_view_size": 25.0},
        {"source": "uia_scroll_pattern", "vertically_scrollable": True, "vertical_percent": 100.0, "vertical_view_size": 25.0},
    ]
    w.scroll_idx = 0
    r_mv = input_control.smart_scroll("down", amount=5, adapters=ad, gate=g)
    assert r_mv["ok"] is True and r_mv["moved"] is True and r_mv["at_end"] is True
    assert r_mv["steps_executed"] == 2 and r_mv["verification_method"] == "uia_scroll_pattern"
    assert cap.calls == []

    # 3. UIA unavailable -> falls back to visual diff and detects end after 2 unchanged frames.
    w.scroll_states = []
    screen_vision.clear_vision_caches()
    frame0 = Image.new("RGB", (800, 600), (20, 20, 20))
    frame1 = Image.new("RGB", (800, 600), (20, 20, 20))
    ImageDraw.Draw(frame1).rectangle([40, 40, 500, 400], fill=(220, 120, 30))
    frames = [frame0, frame1, frame1, frame1]
    idx = {"i": 0}
    class SeqCapture:
        def grab_rgb(self, x, y, ww, hh):
            f = frames[min(idx["i"], len(frames) - 1)]
            idx["i"] += 1
            return f
    ad_vis = AdapterBundle(clock=clk, win32=w, capture=SeqCapture(), launcher=lnch, input_backend=inp)
    r_vis = input_control.smart_scroll("down", amount=6, adapters=ad_vis, gate=g)
    assert r_vis["ok"] is True and r_vis["moved"] is True and r_vis["at_end"] is True
    assert r_vis["verification_method"] == "visual_diff_fallback" and r_vis["end_reason"] == "visual_no_change"
    assert r_vis["steps_executed"] == 3


def test_clipboard_consent_lifecycle_visible_status(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    # Initial status is missing
    s0 = pc_context.clipboard_consent("status", gate=g)
    assert s0["consent"]["status"] == "missing"

    # Denied prompt is visible as denied and reads nothing
    reads = {"n": 0}
    def fake_reader(max_chars=120):
        reads["n"] += 1
        return {"kind": "text", "length": 5, "preview": "HELLO"}

    r_deny = pc_context.clipboard_consent(
        "request",
        gate=g,
        consent_prompter=lambda *a, **kw: {"ok": True, "approved": False, "reason": "user_denied"},
    )
    assert r_deny["ok"] is False and r_deny["code"] == ErrorCode.CLIPBOARD_DENIED.value
    assert pc_context.clipboard_consent("status", gate=g)["consent"]["status"] == "denied"
    assert reads["n"] == 0

    # Approved prompt yields single-use token -> readable once -> replay blocked
    r_ok = pc_context.clipboard_consent(
        "request",
        ttl_s=60,
        gate=g,
        consent_prompter=lambda *a, **kw: {"ok": True, "approved": True, "reason": "user_approved"},
    )
    tok = r_ok["consent_token"]
    assert r_ok["ok"] is True and r_ok["consent_status"] == "granted"
    assert pc_context.clipboard_consent("status", gate=g)["consent"]["has_active_token"] is True

    r_read = pc_context.clipboard_consent("read", token=tok, gate=g, reader=fake_reader)
    assert r_read["ok"] is True and r_read["clipboard"]["preview"] == "HELLO" and reads["n"] == 1
    assert pc_context.clipboard_consent("status", gate=g)["consent"]["status"] == "consumed"

    r_replay = pc_context.clipboard_consent("read", token=tok, gate=g, reader=fake_reader)
    assert r_replay["ok"] is False and r_replay["reason"] == "clipboard_token_already_consumed" and reads["n"] == 1

    # Expired token returns CLIPBOARD_EXPIRED
    exp_tok = g.issue_one_time_consent("clipboard", ttl_s=10.0)
    data = json.loads((tmp_path / "brain" / "consents.json").read_text(encoding="utf-8"))
    data[exp_tok]["exp"] = time.time() - 5.0
    (tmp_path / "brain" / "consents.json").write_text(json.dumps(data), encoding="utf-8")
    r_exp = pc_context.clipboard_consent("read", token=exp_tok, gate=g, reader=fake_reader)
    assert r_exp["ok"] is False and r_exp["code"] == ErrorCode.CLIPBOARD_EXPIRED.value

    # Revoke marks token revoked
    rev_tok = g.issue_one_time_consent("clipboard", ttl_s=60.0)
    assert pc_context.clipboard_consent("revoke", gate=g)["revoked"] == 1
    r_rev = pc_context.clipboard_consent("read", token=rev_tok, gate=g, reader=fake_reader)
    assert r_rev["ok"] is False and r_rev["code"] == ErrorCode.CLIPBOARD_DENIED.value

    # Paused state fails closed for request/read but allows redacted status
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"paused": True, "pause_reason": "test_pause"}), encoding="utf-8")
    assert pc_context.clipboard_consent("status", gate=g)["paused"] is True
    assert pc_context.clipboard_consent("request", gate=g)["code"] == ErrorCode.PAUSED.value
    assert pc_context.clipboard_consent("read", token=rev_tok, gate=g)["code"] == ErrorCode.PAUSED.value


def test_overlay_bridge_fallback_and_find_target_status(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("PC_BRAIN_DISABLE_OVERLAY_BRIDGE", raising=False)
    calls = []
    def fake_send(payload, **_kw):
        calls.append(payload["cmd"])
        if payload["cmd"] == "marker":
            return {"ok": False, "error": "unknown_command: marker"}
        return {"ok": True}

    with patch.object(overlay_bridge, "_send_overlay", side_effect=fake_send):
        res = overlay_bridge.show_target_marker(x=10, y=20, width=100, height=40, from_xy=(300, 300), label="Save", show_ripple=True)
    assert res["ok"] is True and res["mode"] == "legacy_fallback"
    assert calls == ["marker", "box", "arrow", "ripple"]

    # Consent prompt fails closed if overlay unreachable
    with patch.object(overlay_bridge, "_send_overlay", return_value=None):
        deny = overlay_bridge.request_user_consent("Allow?", "test")
    assert deny["ok"] is False and deny["approved"] is False

    # find_on_screen returns target_found without calling OCR when UIA matches strongly
    g, ad, w, cap, inp, lnch, clk = _rich_env(tmp_path, monkeypatch)
    screen_vision.clear_vision_caches()
    obs = Observation(
        session_id=g.session_id, snapshot_id="u1", revision=1, captured_monotonic=clk.monotonic(),
        hwnd=1001, process_id=4242, process_start=1000.0, window_title="Dummy Editor", process_name="dummy.exe",
        client_rect_px=(0, 0, 800, 600), monitor=0, dpi=120,
        elements=[Element(local_id=1, role="Button", short_name="Save File", bounds_px=(100, 100, 90, 32))],
        expires_at=clk.monotonic() + 8.0,
    )
    with patch.object(screen_vision, "_build_observation_from_uia", return_value=obs):
        fres = screen_vision.find_on_screen("Save File", adapters=ad, gate=g)
    assert fres["ok"] is True and fres["action_status"] == ActionStatus.TARGET_FOUND.value
    assert cap.calls == []
