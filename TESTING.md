# PC-Brain Testing Guide v0.2.1 (`TESTING.md`)

## Isolated Test Suite (Zero Real Mouse/Keyboard/Clipboard/DB/Mutex)
`tests/conftest.py` isolates `PC_BRAIN_DATA_DIR`, `SKYDIVE_DATA_DIR`, `PC_BRAIN_MUTEX_NAME`, `TEMP`, `TMP`, and `PYTHONDONTWRITEBYTECODE` **before** importing `pc_brain`.

```powershell
$proj = "C:\Users\pc\.gemini\antigravity\scratch\jarvis-pc-brain"
$env:PYTHONDONTWRITEBYTECODE = "1"
& "$proj\.venv\Scripts\python.exe" -m pytest -v -p no:cacheprovider "$proj\tests"
```

| Test File | Key Assertions | Mode |
|---|---|---|
| `tests/test_phase1_security.py` | Fail-closed latch, no self-resume, pause blocks mutators, stale `click_id` invalidations, privacy defaults, no disk PNGs, mid-stop typing/hotkey/drag release, single-writer `OWNER_BUSY`, URL/path/`.exe` guard, payload-hash idempotency, `dry_run`, redacted logger | ISOLATED |
| `tests/test_phases_2_to_7.py` | Profiles & delta cache, Hindi `UNSUPPORTED_LANGUAGE` + English OCR, UIA+OCR merge, DPI/negative-monitor math, tile-hash diff, SQLite v1→v3 migration, two-project isolation, PPTX no-overwrite, 30s synthetic FFmpeg vertical reel, state machine, MCP stdio | ISOLATED |
| `tests/test_r01_to_r14.py` | R01 stop-after-move & double-click stop & `SendInput==0`; R02 global `emergency_stop` across **two real OS subprocesses**, `read_gate_state` PID-reuse guard & Skydive pause block; R04 raw client-bounds & low-confidence OCR; R05 paused redaction, one-time consent replay block, region & `debug_save` confinement; R06 real v1→v3 rebuild, same `(category, key)` across `alpha`/`beta`, unscoped `forget` denied, lossy downgrade refused; R07 all 3×3 profile transitions; R08 `rg --json` on `C:\`, spaces, Hindi folder, colons, `-dash`, `long.py`; R14 `pyproject.toml==__version__`, policy matrix covers all **29** listed tools; `smart_action` (24 presets, dry-run, pause block) & `1.5s` bounded UIA cache | ISOLATED |
| `test_phase5_synthetic_local_browser_page` | Local `127.0.0.1` synthetic HTML playback flow | SKIPPED / BLOCKED (Playwright absent from `.venv`; global Chromium binary missing) |

## Safe Live Test Harness (Manual Consent Required — NOT Auto-Run)
```powershell
& "$proj\.venv\Scripts\python.exe" "$proj\scripts\safe_live_test.py"
```
Refuses to start if watcher state is missing or paused. Local `Esc` closes only the dummy window; `Ctrl+Alt+X` is the global stop. Focus loss triggers `emergency_stop`.
