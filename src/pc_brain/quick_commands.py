"""Small deterministic command vocabulary shared by the desktop palette and MCP."""
from __future__ import annotations

import time
from typing import Any

from .config import APP_REGISTRY
from .gate import get_gate
from .search_apps import open_target, open_url, window_action
from .smart_actions import smart_action
from . import tasks, security_guard

ALIASES = {"calculator": "calc", "file explorer": "explorer", "files": "explorer",
           "vs code": "vscode", "google chrome": "chrome", "power point": "powerpoint"}
PRESETS = {"desktop": "desktop", "show desktop": "desktop", "settings": "settings",
           "task manager": "task_manager", "snip": "screenshot_snip"}
SITES = {"youtube": "https://www.youtube.com/", "google": "https://www.google.com/"}
EXAMPLES = ["open notepad", "open calculator", "open file explorer", "settings", "show desktop",
            "focus Chrome", "snap left Notepad", "research Windows UI Automation", "google New Delhi weather",
            "youtube new songs in Brave", "browser map in Brave", "list tabs in Chrome",
            "switch to tab YouTube in Brave", "hover button Search", "focus field Search",
            "tab 2 in Brave", "batch list tabs in Brave | list fields | locate field Search",
            "mute video in Brave", "new tab in Chrome", "read page in Chrome", "copy all in Notepad",
            "mark Snow in Telegram", "engine status"]


def run_command(command: str, *, dry_run: bool = False, request_id: str | None = None,
                gate=None, adapters=None) -> dict[str, Any]:
    """Only dispatch specifically supported operations. Never interpret a shell command."""
    start = time.perf_counter()
    g = gate or get_gate()
    if not isinstance(command, str) or len(command) > 4160 or any(ord(ch) < 32 or ord(ch) == 127 for ch in command):
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Use a single-line command."}
    if security_guard.TAGS.search(command):
        return security_guard.blocked()
    text = " ".join(command.split())
    lower = text.casefold()
    if lower.startswith("batch "):
        from .browser_batch import run_batch
        result = run_batch(text[6:].split("|"), dry_run=dry_run, request_id=request_id, gate=g, adapters=adapters)
        if result.get("observations"):
            result["points"] = [f"{obs['step']}. {p}" for obs in result.pop("observations") for p in obs["points"]]
            result["provider"] = "UI Automation"
        return result
    if lower in ("help", "?"):
        return {"ok": True, "examples": EXAMPLES, "apps": sorted(APP_REGISTRY)}
    if lower == "status":
        paused, reason, _ = g.get_effective_pause()
        return {"ok": True, "paused": paused, "reason": reason}
    if lower == "engine status":
        from .windows_engine import diagnostics
        return {"ok": True, "engine": diagnostics() if not dry_run else {"dry_run": True}}
    if not text or len(text) > 512:
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Enter a command of 1 to 512 characters."}
    options = dict(dry_run=dry_run, request_id=request_id, gate=g, adapters=adapters)
    task = tasks.parse(text)
    name = lower.removeprefix("open ")
    if task and task.kind == "open" and "://" not in name:
        name = task.value
    alias = ALIASES.get(name, name)
    if alias in APP_REGISTRY:
        result = open_target(alias, **options)
    elif name in PRESETS:
        result = smart_action(preset=PRESETS[name], **options)
    elif name in SITES:
        result = open_url(SITES[name], **options)
    elif name.startswith(("https://", "http://")) and " " not in name:
        result = open_url(text[5:] if lower.startswith("open ") else text, **options)
    elif task and task.kind != "open":
        result = tasks.execute(task, **options)
    else:
        for prefix, action in (("focus ", "focus"), ("snap left ", "snap_left"),
                               ("snap right ", "snap_right"), ("maximize ", "maximize"),
                               ("minimize ", "minimize"), ("restore ", "restore")):
            if lower.startswith(prefix):
                result = window_action(action, text[len(prefix):], **options)
                break
        else:
            return {"ok": False, "code": "INVALID_INPUT", "detail": "Unknown command or app. Try help.",
                    "examples": EXAMPLES}
    return {**result, "elapsed_ms": round((time.perf_counter() - start) * 1000, 2)}
