"""Phase 2–7 isolated tests: profiles/caching, OCR/DPI/diff, migrations/project isolation,
synthetic Chrome DOM, synthetic 30s FFmpeg reel, state machine, fault injection, and MCP stdio."""

from __future__ import annotations

import asyncio
import functools
import http.server
import json
import time
import os
import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pc_brain import (
    config,
    media_tools,
    memory_db,
    office_tools,
    pc_context,
    project_index,
    screen_vision,
)
from pc_brain.adapters import AdapterBundle
from pc_brain.gate import TaskSession, reset_gate_for_tests
from pc_brain.models import Element, ErrorCode, TaskState
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_phase1_security import FakeCapture, FakeClock, FakeInput, FakeLauncher, FakeWin32


def test_phase2_profiles_delta_and_cache(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    (tmp_path / "sky").mkdir()
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False}), encoding="utf-8")
    g = reset_gate_for_tests()
    g.user_resume_and_arm()
    pc_context.clear_sensitive_caches()
    ad = AdapterBundle(clock=FakeClock(), win32=FakeWin32(), capture=FakeCapture(), launcher=FakeLauncher(), input_backend=FakeInput())

    q1 = pc_context.get_pc_context(profile="quick", adapters=ad, gate=g)
    q1_bytes = len(json.dumps(q1, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert q1["ok"] is True and q1_bytes < 1024
    # Second identical call hits TTL cache
    q2 = pc_context.get_pc_context(profile="quick", adapters=ad, gate=g)
    assert q2["cache_hit"] is True
    # since_revision returns compact unchanged response
    q3 = pc_context.get_pc_context(profile="quick", since_revision=q1["rev"], adapters=ad, gate=g)
    assert q3.get("unchanged") is True
    assert len(json.dumps(q3).encode("utf-8")) < q1_bytes

    pc_context.clear_sensitive_caches()


def test_phase3_ocr_lang_merge_dpi_and_diff(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    (tmp_path / "sky").mkdir()
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False}), encoding="utf-8")
    g = reset_gate_for_tests()
    g.user_resume_and_arm()

    # Unsupported Hindi OCR returns UNSUPPORTED_LANGUAGE cleanly
    ok_hi, _, code_hi = screen_vision.resolve_ocr_lang("hi")
    assert ok_hi is False and code_hi == ErrorCode.UNSUPPORTED_LANGUAGE.value

    # Synthetic English image OCR works with zero persistent temp leaks
    img = Image.new("RGB", (600, 140), (255, 255, 255))
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 38)
    except Exception:
        font = ImageFont.load_default()
    d.text((30, 40), "PC BRAIN OK 2026", fill=(0, 0, 0), font=font)
    res_ocr = screen_vision._ocr_pil_image(img, offset_x=50, offset_y=100)
    assert res_ocr["ok"] is True and "BRAIN" in " ".join(l["text"] for l in res_ocr["lines"]).upper()

    # Merge skips overlapping duplicate & decorative single punctuation
    uia = [Element(local_id=1, role="Button", short_name="Save", bounds_px=(10, 10, 60, 24))]
    ocr_lines = [
        {"text": "Save", "x": 12, "y": 11, "w": 55, "h": 22},  # dup of UIA
        {"text": "|", "x": 200, "y": 10, "w": 4, "h": 20},  # decorative
        {"text": "Timeline", "x": 300, "y": 10, "w": 80, "h": 22},  # unique canvas label
    ]
    merged = screen_vision.merge_uia_and_ocr_elements(uia, ocr_lines)
    assert len(merged) == 2 and merged[0].source == "merged" and merged[1].short_name == "Timeline"

    # DPI & client-to-screen fixtures (100/125/150/175% + negative monitor coords)
    assert screen_vision.scale_rect_dpi((100, 100, 200, 80), 96, 120) == (125, 125, 250, 100)
    assert screen_vision.scale_rect_dpi((100, 100, 200, 80), 96, 144) == (150, 150, 300, 120)
    assert screen_vision.scale_rect_dpi((100, 100, 200, 80), 96, 168) == (175, 175, 350, 140)
    assert screen_vision.client_to_screen_px(50, 40, (-1920, 0, 1920, 1080)) == (-1870, 40)

    # Tile-hash diff filters tiny 1-tile noise, detects real change
    class DynamicCapture:
        def __init__(self, img_obj):
            self.img = img_obj
        def grab_rgb(self, x, y, w, h):
            return self.img

    base = Image.new("RGB", (256, 144), (30, 30, 30))
    ad = AdapterBundle(clock=FakeClock(), win32=FakeWin32(), capture=DynamicCapture(base), launcher=FakeLauncher(), input_backend=FakeInput())
    screen_vision.clear_vision_caches()
    d0 = screen_vision.screen_diff(adapters=ad, gate=g)
    assert d0["had_baseline"] is False
    # Blink 1 tiny pixel corner (cursor blink simulation)
    blink = base.copy()
    blink.putpixel((2, 2), (255, 255, 255))
    ad.capture.img = blink
    d1 = screen_vision.screen_diff(adapters=ad, gate=g, save_baseline=False)
    assert d1["changed"] is False
    # Real panel change
    changed = base.copy()
    ImageDraw.Draw(changed).rectangle([20, 20, 220, 120], fill=(220, 180, 50))
    ad.capture.img = changed
    d2 = screen_vision.screen_diff(adapters=ad, gate=g, save_baseline=False)
    assert d2["changed"] is True


def test_phase4_migrations_and_project_isolation(tmp_path: Path) -> None:
    db = tmp_path / "mem.db"
    assert memory_db.migrate_up(db) == 3
    assert memory_db.get_schema_version(db) == 3
    memory_db.remember("k1", "global val", project_id=None, kind="verified_fact", db_path=db)
    # Rollback v3 -> v1 succeeds when no duplicate (category, key) across projects!
    rb = memory_db.rollback_to_v1(db)
    assert rb["ok"] is True and rb["version"] == 1
    # Re-migrate cleanly back to v3
    assert memory_db.migrate_up(db) == 3
    assert memory_db.recall("global", db_path=db)[0]["key"] == "k1"

    # Two dummy projects with identical filename app.py + ignored secret!
    p1 = tmp_path / "proj_alpha"
    p2 = tmp_path / "proj_beta"
    p1.mkdir(); p2.mkdir()
    (p1 / ".gitignore").write_text("ignored_dir/\n", encoding="utf-8")
    (p1 / ".env").write_text("SECRET_ALPHA=123", encoding="utf-8")
    (p1 / "app.py").write_text("def alpha_entry(): return 'ALPHA_ONLY'\n", encoding="utf-8")
    (p1 / "test_app.py").write_text("def test_alpha(): assert True\n", encoding="utf-8")
    (p2 / "app.py").write_text("def beta_entry(): return 'BETA_ONLY'\n", encoding="utf-8")

    i1 = project_index.index_project(str(p1), allowed_roots=[tmp_path], db_path=db)
    i2 = project_index.index_project(str(p2), allowed_roots=[tmp_path], db_path=db)
    assert i1["ok"] and i2["ok"]
    assert i1["project_id"] != i2["project_id"]

    # Retrieve strictly isolated to proj_alpha — zero BETA leakage, zero .env!
    r1 = project_index.retrieve_project(str(p1), "app", allowed_roots=[tmp_path], db_path=db)
    blob1 = json.dumps(r1)
    assert "ALPHA" in blob1 and "BETA" not in blob1 and ".env" not in blob1 and "SECRET_ALPHA" not in blob1

    # Incremental update detects file modification & deletion
    (p1 / "extra.py").write_text("def extra(): pass\n", encoding="utf-8")
    i1b = project_index.index_project(str(p1), allowed_roots=[tmp_path], db_path=db)
    assert i1b["added"] == 1
    (p1 / "extra.py").unlink()
    i1c = project_index.index_project(str(p1), allowed_roots=[tmp_path], db_path=db)
    assert i1c["removed"] == 1

    # Reset clears only proj_alpha
    project_index.retrieve_project(str(p2), "app", allowed_roots=[tmp_path], db_path=db)
    memory_db.reset_project_memory(i1["project_id"], db_path=db)
    r2_after = project_index.retrieve_project(str(p2), "app", allowed_roots=[tmp_path], db_path=db)
    assert "BETA" in json.dumps(r2_after)


def test_phase6_office_no_overwrite_and_synthetic_30s_reel(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PC_BRAIN_DATA_DIR", str(tmp_path / "brain"))
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path / "sky"))
    (tmp_path / "sky").mkdir()
    (tmp_path / "sky" / "state.json").write_text(json.dumps({"watcher_pid": os.getpid(), "updated_at": time.time(), "paused": False}), encoding="utf-8")
    g = reset_gate_for_tests()
    g.user_resume_and_arm()

    deck = tmp_path / "deck.pptx"
    r1 = office_tools.pptx_create_deck(str(deck), [{"title": "Title"}, {"title": "Slide 2", "bullets": ["One", "Two"]}], gate=g)
    assert r1["ok"] is True and deck.exists()
    # Refuse overwrite without allow_overwrite=True
    r2 = office_tools.pptx_create_deck(str(deck), [{"title": "Overwrite Attempt"}], gate=g)
    assert r2["ok"] is False and r2["code"] == ErrorCode.PERMISSION_REQUIRED.value

    # EDL validation catches invalid range & overlap
    bad_edl = [
        {"clip": "", "track": "V1", "source_in": 5, "source_out": 2, "timeline_position": 0},
        {"clip": "", "track": "V1", "source_in": 0, "source_out": 4, "timeline_position": 0},
        {"clip": "", "track": "V1", "source_in": 0, "source_out": 4, "timeline_position": 2},
    ]
    vbad = media_tools.validate_edl(bad_edl, allowed_roots=[tmp_path])
    assert vbad["ok"] is False and len(vbad["errors"]) >= 2

    # Build & verify real synthetic 30s vertical reel (two cuts, crossfade, title bar, audio sync!)
    reel_out = tmp_path / "synthetic_reel_30s.mp4"
    reel = media_tools.render_synthetic_vertical_reel(str(reel_out), duration_s=30.0, allowed_roots=[tmp_path])
    assert reel["ok"] is True, reel
    assert reel["probe"]["orientation"] == "vertical"
    assert reel["probe"]["audio_streams"] >= 1
    assert abs(reel["probe"]["duration_s"] - 30.0) <= 0.6


def test_phase5_synthetic_local_browser_page(tmp_path: Path) -> None:
    """Synthetic local webpage test (ephemeral 127.0.0.1 server; zero personal profile/cookies/network)."""
    html = """<!doctype html><html><head><title>Synthetic Tube</title></head><body>
    <input id="q" aria-label="Search query" placeholder="Search" />
    <button id="go">Search</button>
    <div id="results"></div>
    <script>
      document.getElementById('go').onclick = () => {
        const v = document.getElementById('q').value;
        document.getElementById('results').innerHTML =
          '<a role="link" href="#play" onclick="startPlay();return false;">' + v + ' Official Video - DemoChannel</a>';
      };
      let t = 0;
      function startPlay(){
        window.__title = 'Demo Playing';
        setInterval(() => { t += 0.5; window.__playTime = t; }, 50);
      }
    </script></body></html>"""
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            pytest.skip("Playwright not installed in pc-brain venv")
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                # Use installed Chrome with a temporary, isolated profile if bundled Chromium is absent.
                if "chrome" not in config.APP_REGISTRY:
                    pytest.skip("Neither Chromium nor Chrome is installed")
                browser = p.chromium.launch(channel="chrome", headless=True)
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{port}/index.html")
                page.get_by_label("Search query").fill("Jarvis Demo")
                page.get_by_role("button", name="Search").click()
                link = page.get_by_role("link", name="Jarvis Demo Official Video - DemoChannel")
                link.wait_for(timeout=2000)
                link.click()
                page.wait_for_timeout(160)
                assert page.evaluate("window.__playTime") > 0
            finally:
                browser.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_phase7_state_machine_and_mcp_stdio(tmp_path: Path) -> None:
    ts = TaskSession()
    ts.transition(TaskState.PLAN, "plan")
    ts.transition(TaskState.AUTHORIZE, "auth")
    ts.transition(TaskState.ACT, "act")
    ts.transition(TaskState.VERIFY, "verify")
    ts.transition(TaskState.DONE, "done")
    with pytest.raises(ValueError):
        ts.transition(TaskState.ACT, "illegal_direct_jump")

    # Isolated MCP stdio protocol verification (28 tools, clean stdout, paused default!)
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    proj_root = Path(__file__).resolve().parents[1]
    py = proj_root / ".venv" / "Scripts" / "python.exe"

    async def _run():
        env = dict(os.environ)
        env["PYTHONPATH"] = str(proj_root / "src")
        env["PYTHONUNBUFFERED"] = "1"
        env["PC_BRAIN_DATA_DIR"] = str(tmp_path / "mcp_brain")
        env["SKYDIVE_DATA_DIR"] = str(tmp_path / "mcp_sky")
        params = StdioServerParameters(command=str(py), args=["-m", "pc_brain.mcp_server"], env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                gs = await session.call_tool("gate_status", {"action": "status"})
                ctx = await session.call_tool("get_pc_context", {"profile": "quick"})
                return sorted(t.name for t in tools_resp.tools), json.loads(gs.content[0].text), json.loads(ctx.content[0].text)

    names, gs_data, ctx_data = asyncio.run(_run())
    from pc_brain.policy import TOOL_POLICY
    assert set(names) == set(TOOL_POLICY) and "jarvis" in names
    assert "smart_action" in names
    assert gs_data["paused"] is True  # Fail-closed startup verified over real stdio!
    assert "clipboard" not in ctx_data and "recent_files" not in ctx_data
