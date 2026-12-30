# Jarvis PC-Brain 0.3.0

The current [Jarvis guide](../antigravity-skydive/README.md) covers setup, usage and verification. The paired overlay is 0.4.0. Earlier progress notes below describe the previous setup.

- The new **jarvis** command shares its parser with the local Run box. PC-Brain exposes 30 tools, and the overlay exposes 13.
- Codex app-server discovery, status and a calculator dry run passed. Both configured launcher profiles passed isolated MCP checks. Antigravity Desktop reported both custom servers blocked by organization policy.
- Startup is paused. A live HUD heartbeat and a shared writer lock protect desktop actions. The two apps do not share chat history.
- The two test suites passed 31 PC-Brain tests and 19 overlay tests. Playwright used an isolated headless Chrome profile for the local browser fixture.

---

## Archived PC-Brain Implementation Progress (`PROGRESS.md`)

Updated: 2026-12-30 · Version: **`0.2.1`**

- **VERIFIED LIVE (synthetic media + DB migration)**: RTX 3050 `h264_nvenc` vs `libx264` 2s & 10s `1080×1920@30fps` encode + zero-error decode (`1277.48 ms` vs `2789.20 ms` on 10s). Real `memory.db` backed up (`backups\db-pre-v3\memory-v2-1798615228.db`, ACL user-only) and migrated cleanly `v2 → v3` (`4` rows preserved, FTS `4` rows, `UNIQUE(project_id, category, key)`, `integrity_check=ok`, `0` FK issues).
- **VERIFIED ISOLATED (v0.2.1 + Skydive-unified & speed upgrades)**: **`24 passed, 1 skipped in 49.73s`** (`exit 0`) covering R01, R02 (2 OS processes + global `emergency_stop`), R04, R05 (paused redaction, one-time consent tokens, region & `debug_save` confinement), R06 (v1→v3 rebuild, composite unique, online backup, lossy rollback guard), R07 (3×3 profiles), R08 (`rg --json` on `C:\`, spaces, Hindi, colons, `-dash`, `long.py`), R11 (PPTX no-overwrite, 30s vertical reel), R13 (payload-hash idempotency, state machine), R14 (`pyproject.toml==__version__==0.2.1`, **29/29 tools** in `TOOL_POLICY`), plus `smart_action` (24 safe shortcut presets), process-name fallback in `find_hwnd_by_title`, and bounded `1.5s` UIA cache (`inspect_screen_map`).
- **UNIFIED LATCH LIVE (`skydive_unified`)**: `pc-brain` (`gate.py`) now follows the Skydive `Ctrl+Alt+X` / HUD pill pause latch directly (no repeated `arm_cli resume` needed while Skydive is unpaused). Missing/corrupt/paused Skydive fails closed; explicit `emergency_stop` stays blocked globally.
- **COMPANION OVERLAY (`antigravity-skydive`)**: `HudPill` now mirrors live `banner.text` (up to 34 chars, TaskPill-style) in `src\skydive_overlay\overlay_app.py` (`14 passed in 18.49s`, exit 0). Rebuilding `dist\AntigravitySkydive\AntigravitySkydive.exe` via `scripts\build_exe.py` is pending user approval.
- **READY FOR RELOAD**: `mcp_config.json` enables `pc-brain` (`0.2.1`) and `skydive-overlay` while disabling `windows-mcp` & `pc_brain_local`; Codex `config.toml` disables `pc_brain_local`. Reload Antigravity so the live `pc-brain` process loads all **29 tools** (`smart_action`), process-name window focus, and the `1.5s` UIA cache.
- **BLOCKED**: Playwright absent from `.venv` & Chromium `chromium-1091` missing (R10 browser test skipped); Hindi OCR pack missing (`en-GB,en-US` only); Adobe Premiere Pro / CapCut / DaVinci Resolve not installed; Everything `es.exe` IPC (Session 0); old 6 screenshots (`678,856 B`) untouched.

See [FIX-VERIFICATION-HI.md](FIX-VERIFICATION-HI.md) for the complete R01–R15 table and pending approvals.
