# PC-Brain Security & Architecture Audit (`AUDIT.md`)

Date: 2026-12-30  
Project: `C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain`  
Backup: `C:\Users\pc\.jarvis-pc-brain\backups\pc-brain-20261230-110302` (ACL restricted to current user, 22 files, restore verified: `0` mismatches)

## 1. Confirmed Phase 1 Findings & Remediation

| ID | Severity | Baseline Location | Reproduced Evidence (BEFORE) | Fix Applied (v0.2.0) | Regression Test | Status |
|---|---|---|---|---|---|---|
| F-01 | CRITICAL | `config.py:114-123` | Missing file -> `paused=False`; corrupt JSON -> `paused=False` | Fail-closed `is_skydive_paused()` + PC-Brain `gate_state.json` startup paused/unarmed + atomic JSON writes + user-only `arm_cli.py` | `test_fail_closed_pause_file_states`, `test_model_cannot_self_resume` | VERIFIED ISOLATED |
| F-02 | CRITICAL | `input_control.py:250-269` | 1-hour-old fake snapshot `FakeOldWindow` emitted 3 click events (`ok=True`) | `click_id` revalidates session, TTL (8s), `snapshot_id`, foreground HWND, PID+`process_start`, visibility, DPI, `client_rect_px`, hit-test (`window_from_point`), `enabled`/`visible`/`clickable` | `test_stale_click_id_all_invalidations` | VERIFIED ISOLATED |
| F-03 | CRITICAL | `search_apps.py:124-148` | Paused `open_target("notepad")` still invoked `subprocess.Popen` (`ok=True`) | All mutating tools (`open_target`, `open_url`, `youtube_search`, `window_action`, `office_inspect_active`, `pptx_create_deck`, input ops) pass `GateService.authorize()` | `test_paused_blocks_all_mutating_ops` | VERIFIED ISOLATED |
| F-04 | HIGH | `mcp_server.py:74-80` | `get_pc_context` defaulted `include_recent=True, include_clipboard=True` (6,006 B) | Defaults strictly OFF; `clipboard`, `recent_files`, `system`, `gpu` omitted unless explicitly requested and unpaused | `test_privacy_defaults_and_no_disk_screenshots` | VERIFIED ISOLATED |
| F-05 | HIGH | `screen_vision.py:103-119` | Nonexistent `window_title` silently returned full desktop `[0, 0, 1920, 1080]` | `_resolve_target_strict()` returns `TARGET_NOT_FOUND` (zero capture calls); protected/password titles & fields return `PROTECTED_TARGET` | `test_privacy_defaults_and_no_disk_screenshots` | VERIFIED ISOLATED |
| F-06 | HIGH | `screen_vision.py:294-315` | `capture_screen_som()` unconditionally saved PNG to disk | Memory-only default (`memory_only=True`, `image_path=None`); opt-in `debug_save=True` writes to bounded `debug_screenshots` (max 5 files); OCR uses auto-deleted `TemporaryDirectory` | `test_privacy_defaults_and_no_disk_screenshots` | VERIFIED ISOLATED |
| F-07 | HIGH | `input_control.py:330-349` | Mid-action pause emitted all 20 events for 10 chars | Chunked typing (1–4 chars), per-step stop/focus/password/takeover checks across `type_unicode_text`, `drag`, `draw_path`, `send_hotkey`; releases ONLY own held keys/buttons in `finally:` | `test_mid_action_stop_and_held_key_release`, `test_drag_releases_button_on_focus_loss_and_takeover` | VERIFIED ISOLATED |
| F-08 | MEDIUM | `search_apps.py` | No URL scheme, UNC, reparse-point, or executable allowlist checks | Strict `http`/`https` URL validation, UNC/symlink/junction/traversal/sensitive-path denial, `.exe`/`.bat`/`.ps1` launch block, `shell=False` argv list | `test_url_path_exe_and_idempotency_and_dry_run` | VERIFIED ISOLATED |
| F-09 | MEDIUM | `memory_db.py` | No migrations, rollback, or `project_id` isolation | Versioned migrations v1 <-> v2 with tested rollback, `project_id` isolation, `kind` separation (`verified_fact`/`user_preference`/`decision`/`note`) | `test_phase4_migrations_and_project_isolation` | VERIFIED ISOLATED |
| F-10 | MEDIUM | `office_tools.py` | `pptx_create_deck` could overwrite existing files | Atomic temp write, refuses overwrite unless `allow_overwrite=True`, disk-free check | `test_phase6_office_no_overwrite_and_synthetic_30s_reel` | VERIFIED ISOLATED |

## 2. Competing Desktop Controllers (Read-Only Inventory — NOT Modified)

| Client Config | Server | Status | Executable Identity | Role / Overlap |
|---|---|---|---|---|
| Antigravity `mcp_config.json` | `pc-brain` | enabled, running | `jarvis-pc-brain\.venv\...\python.exe -m pc_brain.mcp_server` | **Primary controller** (this project) |
| Antigravity `mcp_config.json` | `skydive-overlay` | enabled, running | `antigravity-skydive\.venv\...\python.exe -m skydive_overlay.mcp_server` | Visual overlay + `Ctrl+Alt+X` / double-tap `Esc` hotkey latch (verified in `overlay_app.py:895,911,934,1175`) |
| Antigravity `mcp_config.json` | `windows-mcp` | enabled, running | `C:\Users\pc\.local\bin\windows-mcp.exe serve --exclude-tools Registry --control --control-policy balanced` | **Competing** desktop controller |
| Antigravity `mcp_config.json` | `pc_brain_local` | enabled, running | `Documents\Codex\...\PC-Brain\.venv\...\python.exe -I ...\brain.py serve` | **Competing** desktop controller (also in Codex!) |
| Antigravity `mcp_config.json` | `blender` | enabled | `uvx mcp-for-blender` | App-scoped (Blender 5.3.1 only) |
| Antigravity `mcp_config.json` | `colab-mcp` | enabled | `uvx git+...colab-mcp` | Cloud notebook only |
| Codex `config.toml` | `pc_brain_local` | enabled | Same Codex `brain.py serve` | **Competing** controller in Codex |
| Codex `config.toml` | `node_repl` | enabled | Codex internal `node_repl.exe` | Codex internal REPL |

### Applied Scoped Config Change (Approved by User — 2026-12-30)
Config backup: `C:\Users\pc\.jarvis-pc-brain\backups\configs-20261230-113208` (ACL restricted to current user; no secrets printed).
- Antigravity `mcp_config.json` (JSON parsed & verified): `"disabled": true` set on `windows-mcp` and `pc_brain_local`; `pc-brain`, `skydive-overlay`, `blender`, `colab-mcp` kept `disabled=False`.
- Codex `config.toml` (TOML parsed & verified): `enabled = false` set under `[mcp_servers.pc_brain_local]`; `node_repl` kept `enabled=True`.
- Reload of Antigravity & Codex is required before currently running old MCP processes exit and v0.2 `pc-brain` takes exclusive control.

## 3. Existing Data Dir Inventory (No Files Deleted)
- `C:\Users\pc\.jarvis-pc-brain`: 3 files, `60,475` bytes
- `C:\Users\pc\.jarvis-pc-brain\screenshots`: 5 files, `191,618` bytes (left untouched awaiting user decision)
