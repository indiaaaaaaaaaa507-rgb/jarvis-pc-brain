"""Comprehensive isolated regression tests covering R01–R14 (zero real desktop/clipboard/DB/mutex)."""

from __future__ import annotations

import asyncio
import json
import time
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pc_brain import (
    __version__,
    config,
    input_control,
    mcp_server,
    media_tools,
    memory_db,
    office_tools,
    pc_context,
    policy,
    project_index,
    screen_vision,
)
from pc_brain.adapters import AdapterBundle
from pc_brain.gate import GateService, reset_gate_for_tests
from pc_brain.models import Element, ErrorCode, Observation
from test_phase1_security import FakeCapture, FakeClock, FakeInput, FakeLauncher, FakeWin32


def _iso_env(tmp_path: Path, monkeypatch, arm: bool = True, on_event=None):
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    monkeypatch.setenv("PC_BRAIN_MUTEX_NAME", f"Local\\PcBrainTest_{uuid.uuid4().hex[:10]}")
    (tmp_path / "sky").mkdir(parents=True, exist_ok=True)
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False, "pause_reason": ""}), encoding="utf-8")
    g = reset_gate_for_tests()
    if arm:
        g.user_resume_and_arm(ttl_s=600, reason="test_arm")
    w = FakeWin32()
    cap = FakeCapture()
    inp = FakeInput(on_event=on_event)
    lnch = FakeLauncher()
    clk = FakeClock()
    ad = AdapterBundle(clock=clk, win32=w, capture=cap, launcher=lnch, input_backend=inp)
    return g, ad, w, cap, inp, lnch, clk


def test_r01_stop_after_move_emits_zero_down(tmp_path: Path, monkeypatch) -> None:
    holder = {}

    def on_ev(ev):
        # Exact reproduction of R01: stop fires right during the first move!
        if len(holder["inp"].events) == 1:
            holder["g"].stop_token.trigger("stop_after_move")

    g, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=True, on_event=on_ev)
    holder["g"], holder["inp"] = g, inp

    res = input_control.mouse_action("click", 100, 100, adapters=ad, gate=g)
    assert res["ok"] is False and res["blocked"] is True
    assert res["code"] == ErrorCode.PAUSED.value
    # ZERO left-down or left-up events emitted after stop!
    assert len(inp.events) == 1
    assert not any(e[1] == input_control.MOUSEEVENTF_LEFTDOWN for e in inp.events)

    # Double-click stop between click 1 and click 2 emits zero 2nd down
    g.stop_token.clear()
    inp.events.clear()
    def on_dbl(ev):
        if ev[0] == "mouse" and ev[1] == input_control.MOUSEEVENTF_LEFTUP:
            g.stop_token.trigger("stop_after_first_click")
    inp.on_event = on_dbl
    rd = input_control.mouse_action("double_click", 100, 100, adapters=ad, gate=g)
    assert rd["blocked"] is True
    downs = [e for e in inp.events if e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTDOWN]
    ups = [e for e in inp.events if e[0] == "mouse" and e[1] == input_control.MOUSEEVENTF_LEFTUP]
    assert len(downs) == 1 and len(ups) == 1

    # Partial/failed SendInput (rc=0) returns UNKNOWN_OUTCOME, never ok=True!
    g.stop_token.clear()
    class FailInput(FakeInput):
        def send_mouse_raw(self, flags, x=None, y=None, data=0):
            return 0
    ad_fail = AdapterBundle(clock=clk, win32=w, capture=cap, launcher=lnch, input_backend=FailInput())
    rf = input_control.mouse_action("click", 100, 100, adapters=ad_fail, gate=g)
    assert rf["ok"] is False and rf["code"] == ErrorCode.UNKNOWN_OUTCOME.value


def test_r02_owner_isolation_and_two_os_processes(tmp_path: Path, monkeypatch) -> None:
    g1, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=True)
    # 1. Explicit emergency_stop locks BOTH this instance AND a separate OS subprocess!
    g1.emergency_stop("global_stop_test")
    assert g1.get_effective_pause()[0] is True
    # 2. PID reuse / stale generation / owner mismatch on raw gate_state check ALWAYS fails closed!
    g_reuse = GateService(pid=g1.owner_pid, create_time=g1.owner_create_time + 50.0, session_id=g1.session_id)
    assert g_reuse.read_gate_state()["paused"] is True
    # 3. Separate OS subprocess sees the persisted emergency_stop and stays PAUSED!
    proj_src = str(Path(__file__).resolve().parents[1] / "src")
    child_code = (
        "import json; from pc_brain.gate import GateService; "
        "g = GateService(); p, r, _ = g.get_effective_pause(); "
        "print(json.dumps({'paused': p, 'reason': r}))"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = proj_src
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc_b = subprocess.run([sys.executable, "-c", child_code], env=env, capture_output=True, text=True, timeout=10)
    assert proc_b.returncode == 0, proc_b.stderr
    b_out = json.loads(proc_b.stdout.strip())
    assert b_out["paused"] is True
    # 4. Missing or paused Skydive latch also blocks everything globally!
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"paused": True, "pause_reason": "Ctrl+Alt+X"}), encoding="utf-8")
    assert g1.get_effective_pause()[0] is True


def test_r04_strict_bounds_and_ocr_confidence(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=True)
    # Raw coordinate outside target client rect (800x600) MUST be rejected!
    res_oob = input_control.mouse_action("click", 950, 700, adapters=ad, gate=g)
    assert res_oob["ok"] is False and res_oob["code"] == ErrorCode.TARGET_CHANGED.value
    assert inp.events == []

    # Low-confidence OCR element MUST be rejected as AMBIGUOUS!
    obs = Observation(
        session_id=g.session_id, snapshot_id="ocr1", revision=1, captured_monotonic=clk.monotonic(),
        hwnd=1001, process_id=42, process_start=1000.0, window_title="Dummy Editor", process_name="dummy.exe",
        client_rect_px=(0, 0, 800, 600), monitor=0, dpi=120,
        elements=[Element(local_id=1, role="OCRText", short_name="Delete", bounds_px=(20, 20, 60, 24), source="ocr", confidence=0.5, clickable=True)],
        expires_at=clk.monotonic() + 8.0,
    )
    screen_vision.store_observation(obs)
    r_low = input_control.click_id(1, snapshot_id="ocr1", adapters=ad, gate=g)
    assert r_low["ok"] is False and r_low["code"] == ErrorCode.AMBIGUOUS.value
    assert inp.events == []


def test_r05_paused_redaction_consent_tokens_and_debug_save(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=False)
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"paused": True, "pause_reason": "Ctrl+Alt+X"}), encoding="utf-8")
    # Paused quick returns redacted status ONLY — zero window title/app/explorer/clipboard!
    ctx_p = pc_context.get_pc_context(profile="quick", adapters=ad, gate=g)
    assert ctx_p["paused"] is True and ctx_p["redacted"] is True
    assert "fg" not in ctx_p and "windows" not in ctx_p and "clipboard" not in ctx_p

    # Paused MCP write/search/memory tools blocked!
    assert json.loads(mcp_server.remember("k", "v", project_id="p1"))["blocked"] is True
    assert json.loads(mcp_server.forget("k", project_id="p1"))["blocked"] is True
    assert json.loads(mcp_server.search_files("x", folder=str(tmp_path)))["blocked"] is True

    # Arm and test one-time consent token enforcement!
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False, "pause_reason": ""}), encoding="utf-8")
    g.user_resume_and_arm(ttl_s=600)
    # Flag alone is NOT permission!
    no_tok = pc_context.get_pc_context(profile="quick", include_clipboard=True, adapters=ad, gate=g)
    assert no_tok["ok"] is False and no_tok["code"] == ErrorCode.PERMISSION_REQUIRED.value

    # Valid single-use token succeeds ONCE then fails on replay!
    tok = g.issue_one_time_consent("clipboard", ttl_s=60.0)
    with patch.object(pc_context, "get_clipboard_preview", return_value={"kind": "text", "length": 4, "preview": "MOCK"}):
        with patch.object(pc_context, "list_visible_windows", return_value=[]):
            with patch.object(pc_context, "get_monitors", return_value=[]):
                with patch.object(pc_context, "get_open_explorer_paths", return_value=[]):
                    ok1 = pc_context.get_pc_context(profile="quick", include_clipboard=True, clipboard_consent_token=tok, adapters=ad, gate=g)
                    replay = pc_context.get_pc_context(profile="quick", include_clipboard=True, clipboard_consent_token=tok, adapters=ad, gate=g)
    assert ok1["ok"] is True and ok1["clipboard"]["preview"] == "MOCK"
    assert replay["ok"] is False and replay["code"] == ErrorCode.PERMISSION_REQUIRED.value

    # Region outside authorized foreground window (800x600) denied!
    reg_oob = screen_vision.ocr_screen(region=[1000, 700, 100, 100], adapters=ad, gate=g)
    assert reg_oob["ok"] is False and reg_oob["code"] == ErrorCode.PERMISSION_REQUIRED.value

    # debug_save outside debug_screenshots denied!
    with patch.object(screen_vision, "_build_observation_from_uia") as m_u:
        m_u.return_value = Observation(session_id=g.session_id, snapshot_id="s9", revision=1, captured_monotonic=clk.t, hwnd=1001, process_id=42, process_start=1000.0, window_title="Dummy Editor", process_name="dummy.exe", client_rect_px=(0, 0, 800, 600), monitor=0, dpi=120, elements=[Element(local_id=i, role="Button", short_name=f"B{i}", bounds_px=(i*10, 10, 18, 18)) for i in range(1, 12)], expires_at=clk.t + 8.0)
        dbg_bad = screen_vision.capture_screen_som(debug_save=True, output_path=str(tmp_path / "escape.png"), adapters=ad, gate=g)
    assert dbg_bad["ok"] is False and dbg_bad["code"] == ErrorCode.PERMISSION_REQUIRED.value


def test_r06_composite_unique_backup_and_lossy_rollback_guard(tmp_path: Path) -> None:
    db = tmp_path / "mem_r06.db"
    # Seed legacy v1 schema with UNIQUE(category, key) to verify real v1->v3 rebuild!
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE memories (id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, key TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL, UNIQUE(category, key))")
    conn.execute("INSERT INTO memories(category, key, content, tags, updated_at) VALUES ('note', 'legacy_key', 'old_val', '', 1.0)")
    conn.commit()
    conn.close()

    # Backup before migration via SQLite online backup API
    bkp = memory_db.backup_sqlite(db, tmp_path / "mem_backup.db")
    assert bkp["ok"] is True and bkp["integrity"] == "ok"

    assert memory_db.migrate_up(db) == 3
    # Same category/key in alpha AND beta -> BOTH survive!
    memory_db.remember("shared_key", "alpha_v1", category="note", project_id="alpha", db_path=db)
    memory_db.remember("shared_key", "beta_v1", category="note", project_id="beta", db_path=db)
    memory_db.remember("shared_key", "alpha_v2", category="note", project_id="alpha", db_path=db)

    a_rows = memory_db.recall("shared_key", project_id="alpha", include_global=False, db_path=db)
    b_rows = memory_db.recall("shared_key", project_id="beta", include_global=False, db_path=db)
    assert len(a_rows) == 1 and a_rows[0]["content"] == "alpha_v2"
    assert len(b_rows) == 1 and b_rows[0]["content"] == "beta_v1"

    # Unscoped forget rejected!
    assert memory_db.forget("shared_key", project_id=None, db_path=db)["ok"] is False
    # Scoped forget deletes ONLY beta; alpha remains!
    memory_db.forget("shared_key", category="note", project_id="beta", db_path=db)
    assert len(memory_db.recall("shared_key", project_id="alpha", include_global=False, db_path=db)) == 1
    assert len(memory_db.recall("shared_key", project_id="beta", include_global=False, db_path=db)) == 0

    # Re-add beta so duplicate exists -> lossy rollback MUST be refused!
    memory_db.remember("shared_key", "beta_v2", category="note", project_id="beta", db_path=db)
    rb = memory_db.rollback_to_v1(db)
    assert rb["ok"] is False and "lossy_downgrade_refused" in rb["detail"]


def test_r07_all_3x3_profile_transitions(tmp_path: Path, monkeypatch) -> None:
    g, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=True)
    pc_context.clear_sensitive_caches()
    with patch.object(pc_context, "list_visible_windows", return_value=[]):
        with patch.object(pc_context, "get_monitors", return_value=[]):
            with patch.object(pc_context, "get_open_explorer_paths", return_value=[]):
                with patch.object(pc_context, "get_system_health", return_value={"cpu_pct": 1.0}):
                    for p_from in ("quick", "normal", "deep"):
                        r1 = pc_context.get_pc_context(profile=p_from, adapters=ad, gate=g)
                        assert r1["ok"] is True
                        for p_to in ("quick", "normal", "deep"):
                            r2 = pc_context.get_pc_context(profile=p_to, since_revision=r1["rev"], adapters=ad, gate=g)
                            assert r2["ok"] is True
                            if p_to in ("normal", "deep"):
                                assert "fg" in r2  # ZERO KeyError 'fg' ever!
                            if p_from != p_to:
                                assert r2.get("unchanged") is not True


def test_r08_rg_json_windows_drive_colon_hindi_and_dash(tmp_path: Path) -> None:
    db = tmp_path / "rg_mem.db"
    proj = tmp_path / "मेरा प्रोजेक्ट with spaces"
    proj.mkdir()
    (proj / "long.py").write_text("# " + ("x" * 700) + "\ndef unique_needle_xyz(): return 'a:b:c'\n-dash_pattern\n", encoding="utf-8")
    project_index.index_project(str(proj), allowed_roots=[tmp_path], db_path=db)

    r_long = project_index.retrieve_project(str(proj), "unique_needle_xyz", allowed_roots=[tmp_path], db_path=db)
    assert r_long["ok"] is True and r_long["count"] >= 1
    assert r_long["results"][0]["source"] == "ripgrep" and r_long["results"][0]["line"] == 2

    r_colon = project_index.retrieve_project(str(proj), "a:b:c", allowed_roots=[tmp_path], db_path=db)
    assert r_colon["ok"] is True and r_colon["count"] >= 1

    r_dash = project_index.retrieve_project(str(proj), "-dash_pattern", allowed_roots=[tmp_path], db_path=db)
    assert r_dash["ok"] is True and r_dash["count"] >= 1


def test_r14_version_sync_policy_matrix_and_mcp_stdio(tmp_path: Path) -> None:
    pyproj = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert f'version = "{__version__}"' in pyproj

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    proj_root = Path(__file__).resolve().parents[1]
    py = proj_root / ".venv" / "Scripts" / "python.exe"

    async def _run():
        env = dict(os.environ)
        env["PYTHONPATH"] = str(proj_root / "src")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PC_BRAIN_DATA_DIR"] = str(tmp_path / "stdio_brain")
        env["SKYDIVE_DATA_DIR"] = str(tmp_path / "stdio_sky")
        env["PC_BRAIN_MUTEX_NAME"] = f"Local\\PcBrainStdio_{uuid.uuid4().hex[:8]}"
        params = StdioServerParameters(command=str(py), args=["-m", "pc_brain.mcp_server"], env=env)
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as sess:
                await sess.initialize()
                tl = await sess.list_tools()
                gs = await sess.call_tool("gate_status", {"action": "status"})
                ctx = await sess.call_tool("get_pc_context", {"profile": "quick"})
                enc = await sess.call_tool("media_inspect", {"action": "encoders"})
                return sorted(t.name for t in tl.tools), json.loads(gs.content[0].text), json.loads(ctx.content[0].text), json.loads(enc.content[0].text)

    names, gs_data, ctx_data, enc_data = asyncio.run(_run())
    # Every single listed tool MUST be classified in policy.TOOL_POLICY!
    unclassified = set(names) - set(policy.TOOL_POLICY.keys())
    assert not unclassified, f"Unclassified tools: {unclassified}"
    assert "smart_action" in names
    assert gs_data["version"] == __version__ and gs_data["paused"] is True
    assert ctx_data["paused"] is True and ctx_data.get("redacted") is True and "fg" not in ctx_data
    assert enc_data["ok"] is True and "libx264" in enc_data["encoders"]


def test_smart_action_and_uia_cache(tmp_path: Path, monkeypatch) -> None:
    from pc_brain import smart_actions

    g, ad, w, cap, inp, lnch, clk = _iso_env(tmp_path, monkeypatch, arm=True)
    # 1. Unknown preset rejected
    bad = smart_actions.smart_action(preset="nope", adapters=ad, gate=g)
    assert bad["ok"] is False and bad["code"] == ErrorCode.INVALID_INPUT.value
    # 2. Dry-run preset emits ZERO input events
    dr = smart_actions.smart_action(preset="new_tab", dry_run=True, adapters=ad, gate=g)
    assert dr["ok"] is True and dr["status"] == "dry_run" and inp.events == []
    # 3. Live fake hotkey preset runs in 1 call
    ok = smart_actions.smart_action(preset="new_tab", adapters=ad, gate=g)
    assert ok["ok"] is True and any(e[0] == "vk" for e in inp.events)
    # 4. Bounded 1.5s UIA cache hits on repeat inspect_screen_map
    screen_vision.clear_vision_caches()
    calls = {"n": 0}
    def fake_build(*a, **kw):
        calls["n"] += 1
        return Observation(
            session_id=g.session_id, snapshot_id=f"u{calls['n']}", revision=calls["n"], captured_monotonic=clk.monotonic(),
            hwnd=1001, process_id=42, process_start=1000.0, window_title="Dummy Editor", process_name="dummy.exe",
            client_rect_px=(0, 0, 800, 600), monitor=0, dpi=120, elements=[], expires_at=clk.monotonic() + 8.0,
        )
    with patch.object(screen_vision, "_build_observation_from_uia", side_effect=fake_build):
        r1 = screen_vision.inspect_screen_map(adapters=ad, gate=g)
        r2 = screen_vision.inspect_screen_map(adapters=ad, gate=g)
    assert r1["cache_hit"] is False and r2["cache_hit"] is True and calls["n"] == 1
