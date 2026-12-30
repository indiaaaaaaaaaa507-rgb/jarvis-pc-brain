"""Phase 1 mandatory security regression tests (100% isolated — zero real mouse/keyboard/window/clipboard)."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pc_brain import config, input_control, logging_util, office_tools, pc_context, screen_vision, search_apps
from pc_brain.adapters import AdapterBundle
from pc_brain.gate import GateService, reset_gate_for_tests
from pc_brain.models import Element, ErrorCode, Observation


class FakeClock:
    def __init__(self, t: float = 100.0) -> None:
        self.t = t

    def now(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


class FakeWin32:
    def __init__(self) -> None:
        self.fg = 1001
        self.titles = {1001: "Dummy Editor", 2002: "Other App", 3003: "Bitwarden Password Vault"}
        self.rects = {1001: (0, 0, 800, 600), 2002: (0, 0, 800, 600)}
        self.client_rects = {1001: (0, 0, 800, 600), 2002: (0, 0, 800, 600)}
        self.pids = {1001: (42, 1000.0), 2002: (99, 2000.0)}
        self.dpi = {1001: 120, 2002: 96}
        self.minimized: set[int] = set()
        self.hit_hwnd: int | None = None
        self.cursor = (100, 100)
        self.password_focused = False
        self.vdesk = (0, 0, 1920, 1080)

    def get_foreground_hwnd(self) -> int:
        return self.fg

    def get_window_title(self, hwnd: int) -> str:
        return self.titles.get(hwnd, "")

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        return self.rects.get(hwnd, (0, 0, 0, 0))

    def get_client_rect_screen(self, hwnd: int) -> tuple[int, int, int, int]:
        return self.client_rects.get(hwnd, (0, 0, 0, 0))

    def get_window_pid_and_start(self, hwnd: int) -> tuple[int, float]:
        return self.pids.get(hwnd, (0, 0.0))

    def get_window_process_name(self, pid: int) -> str:
        return "dummy.exe" if pid == 42 else "other.exe"

    def is_window_valid(self, hwnd: int) -> bool:
        return hwnd in self.titles

    def is_window_visible(self, hwnd: int) -> bool:
        return hwnd in self.titles

    def is_window_minimized(self, hwnd: int) -> bool:
        return hwnd in self.minimized

    def get_dpi_for_hwnd(self, hwnd: int) -> int:
        return self.dpi.get(hwnd, 96)

    def window_from_point(self, x: int, y: int) -> int:
        return self.hit_hwnd if self.hit_hwnd is not None else self.fg

    def get_cursor_pos(self) -> tuple[int, int]:
        return self.cursor

    def find_hwnd_by_title(self, title_or_hwnd: str) -> int | None:
        for h, t in self.titles.items():
            if title_or_hwnd.lower() in t.lower():
                return h
        return None

    def get_virtual_desktop(self) -> tuple[int, int, int, int]:
        return self.vdesk

    def is_focused_password_field(self) -> bool:
        return self.password_focused


class FakeCapture:
    def __init__(self) -> None:
        self.calls: list[tuple[int, int, int, int]] = []

    def grab_rgb(self, x: int, y: int, w: int, h: int) -> Image.Image:
        self.calls.append((x, y, w, h))
        return Image.new("RGB", (max(1, w), max(1, h)), (240, 240, 240))


class FakeInput:
    def __init__(self, on_event=None, win32: FakeWin32 | None = None) -> None:
        self.events: list[tuple] = []
        self.on_event = on_event
        self._win32 = win32

    def send_mouse_raw(self, flags: int, x=None, y=None, data: int = 0) -> int:
        if self._win32 is not None and x is not None and y is not None:
            self._win32.cursor = (int(x), int(y))
        self.events.append(("mouse", flags, x, y, data))
        if self.on_event:
            self.on_event(self.events[-1])
        return 1

    def send_vk(self, vk: int, keyup: bool = False) -> int:
        self.events.append(("vk", vk, keyup))
        if self.on_event:
            self.on_event(self.events[-1])
        return 1

    def send_unicode_char(self, ch: str) -> int:
        self.events.append(("char", ch))
        if self.on_event:
            self.on_event(self.events[-1])
        return 2


class FakeLauncher:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def popen(self, argv: list[str], timeout_s: float = 5.0) -> int:
        self.calls.append(list(argv))
        return 12345


def _env_fixture(tmp_path: Path, monkeypatch, arm: bool = True, on_event=None):
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    sky = tmp_path / "sky"
    sky.mkdir(parents=True, exist_ok=True)
    (sky / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False, "pause_reason": ""}), encoding="utf-8")
    g = reset_gate_for_tests()
    if arm:
        g.user_resume_and_arm(ttl_s=600, reason="test_arm")
    w = FakeWin32()
    cap = FakeCapture()
    inp = FakeInput(on_event=on_event, win32=w)
    lnch = FakeLauncher()
    clk = FakeClock()
    ad = AdapterBundle(clock=clk, win32=w, capture=cap, launcher=lnch, input_backend=inp)
    return g, ad, w, cap, inp, lnch, clk


def test_fail_closed_pause_file_states(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    # Missing file -> paused!
    assert config.is_skydive_paused()[0] is True
    sky = tmp_path / "sky"
    sky.mkdir()
    # Corrupt JSON -> paused!
    (sky / "state.json").write_text("{corrupt", encoding="utf-8")
    assert config.is_skydive_paused()[0] is True
    # Invalid schema -> paused!
    (sky / "state.json").write_text(json.dumps({"paused": "false"}), encoding="utf-8")
    assert config.is_skydive_paused()[0] is True
    # Startup GateService starts PAUSED / UNARMED!
    g = reset_gate_for_tests()
    paused, reason, _ = g.get_effective_pause()
    assert paused is True and "fail_closed" in reason


def test_model_cannot_self_resume() -> None:
    from pc_brain import mcp_server

    raw = mcp_server.gate_status(action="resume")
    data = json.loads(raw)
    assert data["ok"] is False
    assert data["code"] == ErrorCode.PERMISSION_REQUIRED.value


def test_paused_blocks_all_mutating_ops(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=False)
    # Under unified single-switch mode, pausing Skydive latch blocks ALL mutating ops!
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"paused": True, "pause_reason": "Ctrl+Alt+X"}), encoding="utf-8")
    assert input_control.mouse_action("click", 10, 10, adapters=ad, gate=g)["blocked"] is True
    assert input_control.mouse_draw_path([[10, 10], [20, 20]], adapters=ad, gate=g)["blocked"] is True
    assert input_control.send_hotkey("ctrl+a", adapters=ad, gate=g)["blocked"] is True
    assert input_control.type_unicode_text("hi", adapters=ad, gate=g)["blocked"] is True
    assert input_control.click_id(1, adapters=ad, gate=g)["blocked"] is True
    assert search_apps.open_target("notepad", adapters=ad, gate=g)["blocked"] is True
    assert search_apps.open_url("https://example.com", adapters=ad, gate=g)["blocked"] is True
    assert search_apps.youtube_search("test", adapters=ad, gate=g)["blocked"] is True
    assert search_apps.window_action("focus", "Dummy", adapters=ad, gate=g)["blocked"] is True
    assert office_tools.office_inspect_active("auto", gate=g)["blocked"] is True
    assert office_tools.pptx_create_deck(str(tmp_path / "a.pptx"), [{"title": "T"}], gate=g)["blocked"] is True
    assert inp.events == []
    assert lnch.calls == []
    assert cap.calls == []


def test_stale_click_id_all_invalidations(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True)

    def _seed_obs(ttl=8.0, session=None, enabled=True):
        obs = Observation(
            session_id=session or g.session_id,
            snapshot_id="snap1",
            revision=1,
            captured_monotonic=clk.monotonic(),
            hwnd=1001,
            process_id=42,
            process_start=1000.0,
            window_title="Dummy Editor",
            process_name="dummy.exe",
            client_rect_px=(0, 0, 800, 600),
            monitor=0,
            dpi=120,
            elements=[Element(local_id=1, role="Button", short_name="Save", bounds_px=(50, 50, 80, 30), enabled=enabled, visible=True, clickable=True)],
            expires_at=clk.monotonic() + ttl,
        )
        screen_vision.store_observation(obs)

    # Window switch
    _seed_obs()
    w.fg = 2002
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.TARGET_CHANGED.value
    # PID reuse
    w.fg = 1001
    w.pids[1001] = (42, 9999.0)
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.TARGET_CHANGED.value
    w.pids[1001] = (42, 1000.0)
    # Modal overlay hit test
    w.hit_hwnd = 2002
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.TARGET_CHANGED.value
    w.hit_hwnd = None
    # Resize
    w.client_rects[1001] = (0, 0, 900, 650)
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.STALE_VIEW.value
    w.client_rects[1001] = (0, 0, 800, 600)
    # DPI change
    w.dpi[1001] = 144
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.STALE_VIEW.value
    w.dpi[1001] = 120
    # Expired TTL
    _seed_obs(ttl=2.0)
    clk.t += 5.0
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.STALE_VIEW.value
    # Wrong session
    _seed_obs(session="other_sess")
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.STALE_VIEW.value
    # Disabled element
    _seed_obs(enabled=False)
    assert input_control.click_id(1, snapshot_id="snap1", adapters=ad, gate=g)["code"] == ErrorCode.TARGET_CHANGED.value
    assert inp.events == []

    # Valid case moves smoothly to element center (90, 65) and emits exactly one click (down + up)!
    _seed_obs()
    ok = input_control.click_id(1, snapshot_id="snap1", show_marker=False, adapters=ad, gate=g)
    moves = [e for e in inp.events if e[0] == "mouse" and e[1] == 0]
    downs = [e for e in inp.events if e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTDOWN]
    ups = [e for e in inp.events if e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTUP]
    assert ok["ok"] is True and ok["action_status"] == "verified" and ok["released_all"] is True
    assert len(moves) >= 2 and (moves[-1][2], moves[-1][3]) == (90, 65)
    assert len(downs) == 1 and len(ups) == 1


def test_privacy_defaults_and_no_disk_screenshots(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True)
    ctx = pc_context.get_pc_context(profile="quick", adapters=ad, gate=g)
    assert "clipboard" not in ctx
    assert "recent_files" not in ctx
    assert "system" not in ctx
    assert "gpu" not in json.dumps(ctx)

    # Missing window -> TARGET_NOT_FOUND, ZERO capture calls!
    res_miss = screen_vision.capture_screen_som(window_title="NO_SUCH_WINDOW", adapters=ad, gate=g)
    assert res_miss["ok"] is False and res_miss["code"] == ErrorCode.TARGET_NOT_FOUND.value
    assert cap.calls == []

    # Protected password window -> PROTECTED_TARGET, ZERO capture calls!
    w.fg = 3003
    res_prot = screen_vision.capture_screen_som(adapters=ad, gate=g)
    assert res_prot["ok"] is False and res_prot["code"] == ErrorCode.PROTECTED_TARGET.value
    assert cap.calls == []

    # Default capture writes ZERO PNG files to disk!
    w.fg = 1001
    brain_dir = tmp_path / "brain"
    with patch.object(screen_vision, "_build_observation_from_uia") as m_uia:
        m_uia.return_value = Observation(
            session_id=g.session_id, snapshot_id="s1", revision=1, captured_monotonic=clk.t,
            hwnd=1001, process_id=42, process_start=1000.0, window_title="Dummy Editor",
            process_name="dummy.exe", client_rect_px=(0, 0, 800, 600), monitor=0, dpi=120,
            elements=[Element(local_id=i, role="Button", short_name=f"B{i}", bounds_px=(i*10, 10, 20, 20)) for i in range(1, 12)],
            expires_at=clk.t + 8.0,
        )
        res_som = screen_vision.capture_screen_som(include_ocr="auto", adapters=ad, gate=g)
    assert res_som["ok"] is True and res_som["memory_only"] is True and res_som["image_path"] is None
    assert list(brain_dir.rglob("*.png")) == []


def test_mid_action_stop_and_held_key_release(tmp_path: Path, monkeypatch) -> None:
    holder = {}

    def on_ev(ev):
        if len(holder["inp"].events) == 2:
            holder["g"].stop_token.trigger("mid_test_stop")

    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True, on_event=on_ev)
    holder["g"] = g
    holder["inp"] = inp

    # Typing stops after 2 chars instead of sending all 12!
    res = input_control.type_unicode_text("ABCDEFGHIJKL", chunk_size=1, adapters=ad, gate=g)
    assert res["ok"] is False and res["blocked"] is True and res["typed_chars"] == 2

    # Hotkey mid-stop ALWAYS releases ONLY keys pressed by this action!
    inp.events.clear()
    g.stop_token.clear()
    def on_hk(ev):
        if ev[0] == "vk" and ev[2] is False:
            g.stop_token.trigger("stop_during_hotkey")
    inp.on_event = on_hk
    res_hk = input_control.send_hotkey("ctrl+shift+s", adapters=ad, gate=g)
    assert res_hk["blocked"] is True
    # Only ctrl pressed (0x11 down), then immediately released (0x11 up) in finally!
    downs = [e[1] for e in inp.events if e[0] == "vk" and e[2] is False]
    ups = [e[1] for e in inp.events if e[0] == "vk" and e[2] is True]
    assert set(downs) == set(ups) and len(downs) == 1


def test_drag_releases_button_on_focus_loss_and_takeover(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True)

    state = {"saw_down": False, "drag_moves": 0}
    def on_drag(ev):
        if ev[0] == "mouse" and ev[1] == input_control.MOUSEEVENTF_LEFTDOWN:
            state["saw_down"] = True
        elif state["saw_down"] and ev[0] == "mouse" and ev[2] is not None:
            state["drag_moves"] += 1
            if state["drag_moves"] >= 2:
                w.fg = 2002  # simulate focus loss mid-drag

    inp.on_event = on_drag
    res = input_control.mouse_action("drag", 10, 10, to_x=200, to_y=200, steps=20, show_marker=False, adapters=ad, gate=g)
    assert res["blocked"] is True and res["code"] == ErrorCode.TARGET_CHANGED.value
    assert res["action_status"] == "focus_changed" and res["released_all"] is True
    # Verify LEFTUP was emitted in finally!
    assert any(e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTUP for e in inp.events)

    # User takeover mid-drag (cursor jumped >45px) stops immediately & releases button!
    w.fg = 1001
    w.cursor = (100, 100)
    inp.events.clear()
    state2 = {"saw_down": False, "drag_moves": 0}
    def on_takeover(ev):
        if ev[0] == "mouse" and ev[1] == input_control.MOUSEEVENTF_LEFTDOWN:
            state2["saw_down"] = True
        elif state2["saw_down"] and ev[0] == "mouse" and ev[2] is not None:
            state2["drag_moves"] += 1
            if state2["drag_moves"] >= 2:
                w.cursor = (900, 900)
    inp.on_event = on_takeover
    res2 = input_control.mouse_action("drag", 10, 10, to_x=200, to_y=200, steps=20, show_marker=False, adapters=ad, gate=g)
    assert res2["blocked"] is True and res2["code"] == ErrorCode.PAUSED.value
    assert res2["action_status"] == "physical_input" and res2["released_all"] is True
    assert "user_takeover" in res2["reason"]
    assert any(e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTUP for e in inp.events)


def test_single_writer_owner_busy(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True)
    results = []
    with g.acquire_writer(timeout_s=0.3) as got_first:
        assert got_first is True
        t = threading.Thread(target=lambda: results.append(input_control.mouse_action("click", 10, 10, adapters=ad, gate=g)))
        t.start()
        t.join(timeout=2.0)
    assert results and results[0]["code"] == ErrorCode.OWNER_BUSY.value
    assert inp.events == []


def test_url_path_exe_and_idempotency_and_dry_run(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _env_fixture(tmp_path, monkeypatch, arm=True)
    for bad_url in ("javascript:alert(1)", "file:///C:/Windows", "data:text/html,hi", "https://user:pass@example.com"):
        assert search_apps.open_url(bad_url, adapters=ad, gate=g)["ok"] is False
    assert search_apps.open_target(r"\\server\share\x.txt", adapters=ad, gate=g)["ok"] is False
    assert search_apps.open_target(r"C:\Windows\System32\cmd.exe", adapters=ad, gate=g)["ok"] is False
    # Duplicate request_id blocked!
    r1 = input_control.mouse_action("click", 20, 20, request_id="req-once-1", adapters=ad, gate=g)
    r2 = input_control.mouse_action("click", 20, 20, request_id="req-once-1", adapters=ad, gate=g)
    assert r1["ok"] is True
    assert r2["duplicate_blocked"] is True
    # Same request_id with DIFFERENT payload -> rejected as mismatch!
    r3 = input_control.mouse_action("click", 99, 99, request_id="req-once-1", adapters=ad, gate=g)
    assert r3["ok"] is False and r3["code"] == ErrorCode.INVALID_INPUT.value
    # Dry-run emits zero events!
    before = len(inp.events)
    dr = input_control.mouse_action("click", 30, 30, dry_run=True, adapters=ad, gate=g)
    assert dr["ok"] is True and dr["status"] == "dry_run" and len(inp.events) == before
    assert lnch.calls == []


def test_redacted_metadata_logger_strips_secrets() -> None:
    clean = logging_util.sanitize_event(
        {
            "tool": "type_unicode_text",
            "duration_ms": 12.3,
            "code": "OK",
            "query": "SECRET_QUERY",
            "text": "MY_PASSWORD_123",
            "title": "Bank Page",
            "path": r"C:\secret\.env",
            "clipboard": "OTP_999999",
            "url": "https://private.example",
        }
    )
    assert set(clean.keys()) <= logging_util.ALLOWED_FIELDS | {"ts"}
    dump = json.dumps(clean)
    for canary in ("SECRET_QUERY", "MY_PASSWORD_123", "Bank Page", "OTP_999999", "private.example"):
        assert canary not in dump
