# PC-Brain Architecture (`ARCHITECTURE.md`)

See [Jarvis Smart](JARVIS-SMART.md) for the current Windows engine, local commands and web research. The diagrams below describe the original Python host.

## Data Flow
```text
Antigravity skill / task planner
  -> mcp_server.py (33 tools over stdio)
  -> quick_commands.py -> tasks.py -> research.py or guarded desktop operations
  -> browser_controls.py or visible_search.py -> browser_session.py
  -> windows_engine.py -> two private .NET named pipes for UIA and SendInput
  -> gate.py (fail-closed startup, user-arm latch, StopToken, single-writer mutex, idempotency ledger)
  -> pc_context.py / screen_vision.py / project_index.py / office_tools.py / media_tools.py
  -> adapters.py (Clock, Win32, Capture, Input, Launcher protocols — DI testable)
  -> Guarded Windows / Browser / Office / FFmpeg execution
  -> Compact redacted result + metadata-only log (logging_util.py -> bounded JSONL)
```

Browser commands enter through the HUD's private `scripts/run_host.py` palette subprocess or the `jarvis` MCP tool. The shared session owns the browser identity, selected tab, deadline and pointer checks. `native/Browser.cs` reads UI Automation properties in bulk. Only read-only lookups can reuse the previous map. A fresh hit test binds clicks to current controls. During typing the worker checks the selected tab and focused control, then compares the field by length and hash. Actions still use the guarded Windows input adapter. See [browser commands](JARVIS-SMART.md) and [measurements](BENCHMARKS.md).

## Trust Boundaries & Security Design
- **Fail-Closed Startup**: Both `gate_state.json` (PC-Brain own latch) and `AntigravitySkydive\state.json` must be readable and explicitly unpaused/armed. Missing, unreadable, or corrupt state blocks all mutating operations.
- **No Model Self-Resume**: `gate_status` supports only `status` and `pause` (emergency stop). Resuming/arming is exclusively in `python -m pc_brain.arm_cli resume --ttl 1800` (user-run).
- **Single Writer Scope**: `Local\JarvisPcBrainWriterV2` Windows named mutex + thread lock coordinate processes using `pc-brain`. It **cannot** block unrelated external MCP servers or apps running under the same Windows account.
- **Local Stdio Limitation**: Local stdio registration is not cryptographic host identity; PC-Brain opens **no** HTTP ports, **no** remote listeners, and **no** startup services.
- **Untrusted Data**: Screen text, OCR, web DOM, README files, and project files never grant permissions.

## Execution State Machine
`OBSERVE -> PLAN -> AUTHORIZE -> ACT -> VERIFY -> DONE`  
Alternate states: `PAUSED`, `NEEDS_USER`, `FAILED`, `UNKNOWN_OUTCOME`.  
Transitions validated in `gate.TaskSession`.

## Internal Models (`models.py`)
- `Observation`: `session_id`, `snapshot_id`, `revision`, `captured_monotonic`, `hwnd`, `process_id`, `process_start`, `client_rect_px`, `monitor`, `dpi`, `elements[]`, `source`, `truncated`, `expires_at` (8 s TTL).
- `Element`: `local_id`, `role`, `short_name`, `bounds_px`, `enabled`, `visible`, `source` (`uia`|`ocr`|`merged`), `confidence`, `runtime_id`, `parent_group`, `clickable`, `revision`.
- `ErrorCode`: `OK`, `PAUSED`, `OWNER_BUSY`, `STALE_VIEW`, `TARGET_CHANGED`, `TARGET_NOT_FOUND`, `PERMISSION_REQUIRED`, `NOT_FOUND`, `AMBIGUOUS`, `TIMEOUT`, `UNKNOWN_OUTCOME`, `UNSUPPORTED_LANGUAGE`, `PROTECTED_TARGET`, `INVALID_INPUT`, `DRY_RUN`, `LOW_DISK`, `LOCKED_DB`, `OCR_UNAVAILABLE`, `CANCELLED`, `WATCHER_MISSING`.

## Honest Comparison vs OpenAI Skydive
Public OpenAI documentation describes Skydive as streaming live desktop video + microphone audio tokens directly into a custom cloud model (**GPT-6.1 Terra**), enabling mid-sentence actions at 300+ clicks/min. PC-Brain operates purely through local deterministic MCP tools inside Antigravity (zero paid APIs, zero cloud video streams, zero local LLM). Therefore it reduces local tool overhead (sub-millisecond cached context, <1 KB payloads, native APIs before clicks), **without** claiming equal end-to-end speed to a continuous video-token model.
