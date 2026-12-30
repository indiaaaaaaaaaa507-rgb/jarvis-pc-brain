"""Redacted metadata-only stderr logger with bounded retention.

Zero import-time side effects. Never logs query content, titles, paths, clipboard, typed text, or screenshots.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .config import get_data_dir

ALLOWED_FIELDS = frozenset(
    {
        "cid",
        "tool",
        "stage",
        "duration_ms",
        "status",
        "code",
        "result_bytes",
        "cache_hit",
        "retry_count",
        "profile",
        "changed",
        "dry_run",
        "state",
    }
)

MAX_LOG_BYTES = 256 * 1024
MAX_LOG_FILES = 3
_LOCK = threading.Lock()


def get_log_dir() -> Path:
    d = get_data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def sanitize_event(event: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {"ts": round(time.time(), 3), "cid": str(event.get("cid") or uuid.uuid4().hex[:8])[:16]}
    for k, v in event.items():
        if k not in ALLOWED_FIELDS or k == "cid":
            continue
        if isinstance(v, (bool, int, float)) or v is None:
            clean[k] = v
        else:
            clean[k] = str(v)[:48]
    return clean


def _rotate_if_needed(log_dir: Path, active: Path) -> None:
    if active.exists() and active.stat().st_size >= MAX_LOG_BYTES:
        stamp = int(time.time() * 1000)
        try:
            active.replace(log_dir / f"pc_brain_{stamp}.jsonl")
        except OSError:
            pass
    files = sorted(log_dir.glob("pc_brain_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[MAX_LOG_FILES:]:
        try:
            old.unlink()
        except OSError:
            pass


def log_meta(
    tool: str,
    duration_ms: float = 0.0,
    status: str = "ok",
    code: str = "OK",
    result_bytes: int = 0,
    cache_hit: bool = False,
    retry_count: int = 0,
    profile: str | None = None,
    changed: bool | None = None,
    dry_run: bool = False,
    stage: str = "complete",
    emit_stderr: bool = False,
    write_file: bool = True,
) -> dict[str, Any]:
    entry = sanitize_event(
        {
            "tool": tool,
            "stage": stage,
            "duration_ms": round(float(duration_ms), 2),
            "status": status,
            "code": code,
            "result_bytes": int(result_bytes),
            "cache_hit": bool(cache_hit),
            "retry_count": int(retry_count),
            "profile": profile,
            "changed": changed,
            "dry_run": bool(dry_run),
        }
    )
    line = json.dumps(entry, ensure_ascii=True, separators=(",", ":"))
    with _LOCK:
        if emit_stderr:
            try:
                sys.stderr.write(line + "\n")
                sys.stderr.flush()
            except Exception:
                pass
        if write_file:
            try:
                ld = get_log_dir()
                active = ld / "pc_brain_active.jsonl"
                _rotate_if_needed(ld, active)
                with active.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass
    return entry
