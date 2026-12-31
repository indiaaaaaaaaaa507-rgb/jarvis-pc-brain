"""Central tool classification and authorization matrix (every MCP tool MUST be listed)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolPolicy:
    tool_class: str  # read | sensitive_read | write | input | launch | capture | export | administrative
    allow_when_paused: bool = False
    requires_arm: bool = False
    requires_consent: str | None = None  # clipboard | recent_files | overwrite | debug_export
    side_effect: bool = False
    idempotent: bool = True
    timeout_s: float = 5.0


TOOL_POLICY: dict[str, ToolPolicy] = {
    # Administrative / status (always safe to read status or trigger emergency stop)
    "gate_status": ToolPolicy("administrative", allow_when_paused=True, requires_arm=False, side_effect=False, timeout_s=2.0),
    # Read / observation
    "get_cursor_pos": ToolPolicy("read", allow_when_paused=True, requires_arm=False, timeout_s=1.0),
    "get_pc_context": ToolPolicy("read", allow_when_paused=True, requires_arm=False, timeout_s=3.0),  # paused returns redacted status only!
    "clipboard_consent": ToolPolicy("sensitive_read", allow_when_paused=True, requires_arm=False, requires_consent="clipboard", side_effect=False, idempotent=False, timeout_s=60.0),  # status safe while paused; request/read fail closed!
    "highlight_target": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=2.0),
    "search_files": ToolPolicy("read", allow_when_paused=False, requires_arm=False, timeout_s=6.0),
    "search_text": ToolPolicy("read", allow_when_paused=False, requires_arm=False, timeout_s=7.0),
    "recall": ToolPolicy("read", allow_when_paused=False, requires_arm=False, timeout_s=3.0),
    "list_memories": ToolPolicy("read", allow_when_paused=False, requires_arm=False, timeout_s=3.0),
    "office_inspect_active": ToolPolicy("sensitive_read", allow_when_paused=False, requires_arm=False, timeout_s=5.0),
    "media_inspect": ToolPolicy("read", allow_when_paused=True, requires_arm=False, timeout_s=10.0),
    # Capture / screen vision (blocked when paused or protected!)
    "inspect_screen_map": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=5.0),
    "ocr_screen": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=13.0),
    "capture_screen_som": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=13.0),
    "find_on_screen": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=13.0),
    "screen_diff": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=3.0),
    "wait_for_text": ToolPolicy("capture", allow_when_paused=False, requires_arm=False, timeout_s=31.0),
    # Memory / index writes (blocked when paused!)
    "project_context": ToolPolicy("write", allow_when_paused=False, requires_arm=False, side_effect=True, timeout_s=15.0),
    "remember": ToolPolicy("write", allow_when_paused=False, requires_arm=False, side_effect=True, timeout_s=3.0),
    "forget": ToolPolicy("write", allow_when_paused=False, requires_arm=False, side_effect=True, idempotent=False, timeout_s=3.0),
    # Exports / document creation
    "pptx_create_deck": ToolPolicy("export", allow_when_paused=False, requires_arm=False, side_effect=True, idempotent=False, timeout_s=10.0),
    # Input (requires explicit user-armed session + live target + StopToken!)
    "click_id": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=3.0),
    "mouse_action": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=5.0),
    "smart_scroll": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=10.0),
    "mouse_draw_path": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=10.0),
    "send_hotkey": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=3.0),
    "type_unicode_text": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=15.0),
    "jarvis": ToolPolicy("input", requires_arm=True, side_effect=True, idempotent=False, timeout_s=20.0),
    "jarvis_batch": ToolPolicy("input", requires_arm=True, side_effect=True, idempotent=False, timeout_s=20.0),
    "smart_action": ToolPolicy("input", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=10.0),
    # Launch / window control (requires user-armed session!)
    "window_action": ToolPolicy("launch", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=4.0),
    "open_target": ToolPolicy("launch", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=5.0),
    "open_url": ToolPolicy("launch", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=5.0),
    "youtube_search": ToolPolicy("launch", allow_when_paused=False, requires_arm=True, side_effect=True, idempotent=False, timeout_s=5.0),
}
