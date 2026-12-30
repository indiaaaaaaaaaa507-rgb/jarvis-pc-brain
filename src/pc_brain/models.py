"""Typed domain models, error codes, and execution state machine enums for PC-Brain."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ErrorCode(str, Enum):
    OK = "OK"
    PAUSED = "PAUSED"
    OWNER_BUSY = "OWNER_BUSY"
    STALE_VIEW = "STALE_VIEW"
    TARGET_CHANGED = "TARGET_CHANGED"
    FOCUS_CHANGED = "FOCUS_CHANGED"
    TARGET_NOT_FOUND = "TARGET_NOT_FOUND"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    ELEVATED_TARGET = "ELEVATED_TARGET"
    PHYSICAL_INPUT = "PHYSICAL_INPUT"
    NOT_FOUND = "NOT_FOUND"
    AMBIGUOUS = "AMBIGUOUS"
    TIMEOUT = "TIMEOUT"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    PROTECTED_TARGET = "PROTECTED_TARGET"
    INVALID_INPUT = "INVALID_INPUT"
    DRY_RUN = "DRY_RUN"
    LOW_DISK = "LOW_DISK"
    LOCKED_DB = "LOCKED_DB"
    OCR_UNAVAILABLE = "OCR_UNAVAILABLE"
    CANCELLED = "CANCELLED"
    WATCHER_MISSING = "WATCHER_MISSING"
    CLIPBOARD_EXPIRED = "CLIPBOARD_EXPIRED"
    CLIPBOARD_DENIED = "CLIPBOARD_DENIED"
    NO_MOVEMENT = "NO_MOVEMENT"
    END_OF_CONTENT = "END_OF_CONTENT"


class ActionStatus(str, Enum):
    TARGET_FOUND = "target_found"
    EXECUTED = "executed"
    VERIFIED = "verified"
    FOCUS_CHANGED = "focus_changed"
    STALE_CONTEXT = "stale_context"
    PERMISSION_REQUIRED = "permission_required"
    PHYSICAL_INPUT = "physical_input"
    BLOCKED = "blocked"


class TaskState(str, Enum):
    OBSERVE = "OBSERVE"
    PLAN = "PLAN"
    AUTHORIZE = "AUTHORIZE"
    ACT = "ACT"
    VERIFY = "VERIFY"
    DONE = "DONE"
    PAUSED = "PAUSED"
    NEEDS_USER = "NEEDS_USER"
    FAILED = "FAILED"
    UNKNOWN_OUTCOME = "UNKNOWN_OUTCOME"


VALID_TRANSITIONS: dict[TaskState, set[TaskState]] = {
    TaskState.OBSERVE: {TaskState.PLAN, TaskState.PAUSED, TaskState.NEEDS_USER, TaskState.FAILED},
    TaskState.PLAN: {TaskState.AUTHORIZE, TaskState.OBSERVE, TaskState.PAUSED, TaskState.NEEDS_USER, TaskState.FAILED},
    TaskState.AUTHORIZE: {TaskState.ACT, TaskState.PAUSED, TaskState.NEEDS_USER, TaskState.FAILED},
    TaskState.ACT: {TaskState.VERIFY, TaskState.PAUSED, TaskState.NEEDS_USER, TaskState.FAILED, TaskState.UNKNOWN_OUTCOME},
    TaskState.VERIFY: {TaskState.DONE, TaskState.OBSERVE, TaskState.PAUSED, TaskState.NEEDS_USER, TaskState.FAILED, TaskState.UNKNOWN_OUTCOME},
    TaskState.DONE: {TaskState.OBSERVE},
    TaskState.PAUSED: {TaskState.OBSERVE, TaskState.NEEDS_USER, TaskState.FAILED},
    TaskState.NEEDS_USER: {TaskState.OBSERVE, TaskState.PAUSED, TaskState.FAILED},
    TaskState.FAILED: {TaskState.OBSERVE, TaskState.PAUSED},
    TaskState.UNKNOWN_OUTCOME: {TaskState.OBSERVE, TaskState.NEEDS_USER, TaskState.PAUSED},
}


@dataclass
class Element:
    local_id: int
    role: str
    short_name: str
    bounds_px: tuple[int, int, int, int]  # x, y, w, h in physical screen px
    enabled: bool = True
    visible: bool = True
    source: str = "uia"  # uia | ocr | merged | dom
    confidence: float = 1.0
    runtime_id: str | None = None
    parent_group: str = ""
    clickable: bool = True
    revision: int = 0

    @property
    def cx(self) -> int:
        return int(self.bounds_px[0] + self.bounds_px[2] // 2)

    @property
    def cy(self) -> int:
        return int(self.bounds_px[1] + self.bounds_px[3] // 2)

    def to_compact(self) -> dict[str, Any]:
        x, y, w, h = self.bounds_px
        out: dict[str, Any] = {
            "id": self.local_id,
            "r": self.role,
            "n": self.short_name[:60],
            "b": [x, y, w, h],
            "c": [self.cx, self.cy],
            "s": self.source,
        }
        if not self.enabled:
            out["en"] = False
        if self.confidence < 0.99:
            out["cf"] = round(self.confidence, 2)
        if self.parent_group:
            out["g"] = self.parent_group[:30]
        return out

    def to_legacy(self) -> dict[str, Any]:
        x, y, w, h = self.bounds_px
        return {
            "id": self.local_id,
            "name": self.short_name,
            "type": self.role,
            "source": self.source,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "cx": self.cx,
            "cy": self.cy,
            "enabled": self.enabled,
            "visible": self.visible,
            "confidence": round(self.confidence, 3),
            "runtime_id": self.runtime_id,
            "parent_group": self.parent_group,
            "clickable": self.clickable,
            "revision": self.revision,
        }


@dataclass
class Observation:
    session_id: str
    snapshot_id: str
    revision: int
    captured_monotonic: float
    hwnd: int
    process_id: int
    process_start: float
    window_title: str
    process_name: str
    client_rect_px: tuple[int, int, int, int]  # x, y, w, h
    monitor: int
    dpi: int
    focused_element: dict[str, Any] | None = None
    elements: list[Element] = field(default_factory=list)
    source: str = "uia"
    truncated: bool = False
    expires_at: float = 0.0
    is_protected: bool = False
    monitor_rect_px: tuple[int, int, int, int] | None = None
    is_elevated: bool = False
    native_stamp: tuple[int, int] | None = None

    @property
    def scale(self) -> float:
        return round(max(self.dpi / 96.0, 0.5), 3)

    def to_compact(self) -> dict[str, Any]:
        return {
            "sid": self.snapshot_id,
            "rev": self.revision,
            "hwnd": self.hwnd,
            "pid": self.process_id,
            "app": self.process_name,
            "rect": list(self.client_rect_px),
            "dpi": self.dpi,
            "src": self.source,
            "trunc": self.truncated,
            "elements": [e.to_compact() for e in self.elements],
        }


@dataclass
class ActionRequest:
    request_id: str
    operation: str
    target_snapshot_id: str | None = None
    element_id: int | None = None
    scoped_args: dict[str, Any] = field(default_factory=dict)
    expected_state: dict[str, Any] | None = None
    deadline_monotonic: float | None = None
    dry_run: bool = False
    idempotent: bool = False


@dataclass
class ActionResult:
    status: str  # ok | blocked | error | dry_run | unknown
    code: ErrorCode
    changed: bool = False
    verified: bool = False
    elapsed_ms: float = 0.0
    revision: int = 0
    delta: dict[str, Any] | None = None
    requires_user: bool = False
    retryable: bool = False
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.status in ("ok", "dry_run"),
            "status": self.status,
            "code": self.code.value,
            "changed": self.changed,
            "verified": self.verified,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }
        if self.status == "blocked":
            out["blocked"] = True
            out["reason"] = self.detail or self.code.value.lower()
        if self.revision:
            out["revision"] = self.revision
        if self.delta is not None:
            out["delta"] = self.delta
        if self.requires_user:
            out["requires_user"] = True
        if self.retryable:
            out["retryable"] = True
        if self.detail:
            out["detail"] = self.detail[:240]
        if self.data:
            out.update(self.data)
        return out


@dataclass
class PolicyDecision:
    allowed: bool
    code: ErrorCode
    reason: str = ""
    requires_user: bool = False


@dataclass
class StateTransition:
    from_state: TaskState
    to_state: TaskState
    reason: str
    monotonic: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "from": self.from_state.value,
            "to": self.to_state.value,
            "reason": self.reason[:80],
            "t": round(self.monotonic, 3),
        }


def dataclass_to_dict(obj: Any) -> dict[str, Any]:
    return asdict(obj)
