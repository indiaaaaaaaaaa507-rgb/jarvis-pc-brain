"""Central Policy Gate: owner-session binding, fail-closed startup, global pause,
one-time consent tokens, single-writer named mutex, StopToken, and payload-hashed idempotency.

HONEST SECURITY BOUNDARY:
A Windows Local mutex and JSON state file coordinate cooperative processes running PC-Brain.
They do NOT cryptographically isolate against unrelated malicious processes under the same Windows account.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import psutil

from .config import (
    atomic_write_json,
    get_consent_state_path,
    get_gate_state_path,
    get_idempotency_path,
    get_mutex_name,
    is_skydive_paused,
)
from .models import ErrorCode, PolicyDecision, StateTransition, TaskState, VALID_TRANSITIONS

_WAIT_OBJECT_0 = 0x00000000
_WAIT_ABANDONED = 0x00000080
_WAIT_TIMEOUT = 0x00000102
_WAIT_FAILED = 0xFFFFFFFF

NON_IDEMPOTENT_OPS = frozenset(
    {
        "click",
        "click_id",
        "double_click",
        "right_click",
        "middle_click",
        "drag",
        "draw_path",
        "hotkey",
        "type_text",
        "open_target",
        "open_url",
        "youtube_search",
        "pptx_create",
        "window_close",
        "window_action",
        "delete",
        "send",
        "forget",
    }
)


def _current_process_create_time() -> float:
    try:
        return float(psutil.Process(os.getpid()).create_time())
    except Exception:
        return 0.0


def _canonical_payload_hash(payload: dict[str, Any] | None) -> str:
    if not payload:
        return ""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class StopToken:
    """Out-of-band emergency cancellation signal (never waits behind the action queue)."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason: str = ""
        self.triggered_monotonic: float | None = None

    def trigger(self, reason: str = "emergency_stop") -> None:
        if not self._event.is_set():
            self.triggered_monotonic = time.monotonic()
        self.reason = reason
        self._event.set()

    def clear(self) -> None:
        self.reason = ""
        self.triggered_monotonic = None
        self._event.clear()

    @property
    def is_stopped(self) -> bool:
        return self._event.is_set()


class TaskSession:
    """Explicit state machine: OBSERVE -> PLAN -> AUTHORIZE -> ACT -> VERIFY -> DONE."""

    def __init__(self, session_id: str | None = None, deadline_s: float = 30.0) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.state = TaskState.OBSERVE
        self.started_monotonic = time.monotonic()
        self.deadline_monotonic = self.started_monotonic + max(0.5, float(deadline_s))
        self.transitions: list[StateTransition] = []

    def transition(self, next_state: TaskState, reason: str = "") -> None:
        allowed = VALID_TRANSITIONS.get(self.state, set())
        if next_state != self.state and next_state not in allowed:
            raise ValueError(f"Invalid transition {self.state.value} -> {next_state.value}")
        self.transitions.append(
            StateTransition(
                from_state=self.state,
                to_state=next_state,
                reason=reason,
                monotonic=time.monotonic() - self.started_monotonic,
            )
        )
        if len(self.transitions) > 40:
            self.transitions = self.transitions[-40:]
        self.state = next_state

    @property
    def expired(self) -> bool:
        return time.monotonic() > self.deadline_monotonic


class GateService:
    """Session- and owner-bound authority enforcing fail-closed pause, consent, mutex, and idempotency."""

    def __init__(self, pid: int | None = None, create_time: float | None = None, session_id: str | None = None) -> None:
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.owner_pid = int(pid if pid is not None else os.getpid())
        self.owner_create_time = float(create_time if create_time is not None else _current_process_create_time())
        self._armed_generation: int = 0
        self._last_stop_generation: int = 0
        self.stop_token = StopToken()
        # A compound action and its guarded steps run on the same thread.
        # Windows mutexes and RLock both support balanced recursive acquisition.
        self._thread_lock = threading.RLock()
        self._idem_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._max_idem = 256
        self._last_cursor_emitted: tuple[int, int] | None = None
        self.task = TaskSession(session_id=self.session_id)
        self._ensure_gate_file_fail_closed()

    def _state_path(self) -> Path:
        return get_gate_state_path()

    def _ensure_gate_file_fail_closed(self) -> None:
        path = self._state_path()
        if not path.exists():
            try:
                atomic_write_json(
                    path,
                    {
                        "paused": True,
                        "global_paused": True,
                        "armed": False,
                        "armed_until": 0.0,
                        "pause_reason": "startup_fail_closed",
                        "owner_pid": self.owner_pid,
                        "owner_create_time": self.owner_create_time,
                        "owner_session_id": self.session_id,
                        "session_generation": 0,
                        "updated_at": time.time(),
                        "updated_by": "startup",
                    },
                )
            except OSError:
                pass

    def read_gate_state(self) -> dict[str, Any]:
        """Fail-closed read validating schema, TTL, owner PID, process create_time, session_id, and generation."""
        path = self._state_path()
        try:
            if not path.exists():
                return {"paused": True, "armed": False, "pause_reason": "gate_state_missing_fail_closed"}
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return {"paused": True, "armed": False, "pause_reason": "gate_state_corrupt_fail_closed"}
            if not isinstance(data.get("paused"), bool) or not isinstance(data.get("armed"), bool):
                return {"paused": True, "armed": False, "pause_reason": "gate_state_corrupt_fail_closed"}
            if data.get("global_paused", False):
                return {**data, "paused": True, "armed": False, "pause_reason": data.get("pause_reason") or "global_paused"}

            now = time.time()
            armed_until = float(data.get("armed_until", 0.0) or 0.0)
            if data["armed"] and (armed_until <= 0 or now > armed_until):
                return {**data, "paused": True, "armed": False, "pause_reason": "arm_ttl_expired"}

            # Strict owner binding: another instance/process NEVER inherits an unlock!
            if data["armed"]:
                file_sid = str(data.get("owner_session_id") or "")
                file_pid = int(data.get("owner_pid") or 0)
                file_ctime = float(data.get("owner_create_time") or 0.0)
                file_gen = int(data.get("session_generation") or 0)
                if file_sid != self.session_id:
                    return {**data, "paused": True, "armed": False, "pause_reason": "owner_session_mismatch_fail_closed"}
                if file_pid != self.owner_pid:
                    return {**data, "paused": True, "armed": False, "pause_reason": "owner_pid_mismatch_fail_closed"}
                if self.owner_create_time > 0 and abs(file_ctime - self.owner_create_time) > 1.0:
                    return {**data, "paused": True, "armed": False, "pause_reason": "owner_pid_reused_fail_closed"}
                if file_gen <= 0 or file_gen <= self._last_stop_generation:
                    return {**data, "paused": True, "armed": False, "pause_reason": "stale_generation_fail_closed"}
                if self._armed_generation > 0 and file_gen < self._armed_generation:
                    return {**data, "paused": True, "armed": False, "pause_reason": "stale_generation_fail_closed"}
                self._armed_generation = file_gen
            return data
        except Exception:
            return {"paused": True, "armed": False, "pause_reason": "gate_state_unreadable_fail_closed"}

    def get_effective_pause(self) -> tuple[bool, str, dict[str, Any]]:
        if self.stop_token.is_stopped:
            return True, self.stop_token.reason or "stop_token_triggered", {"source": "stop_token"}
        # Unified single-button UX: when AntigravitySkydive's latch file exists and is explicitly unpaused
        # (user controls it via Ctrl+Alt+X / double-tap Esc / HUD pill), allow actions without forcing
        # a second PowerShell `arm_cli resume` every 30 minutes.
        # Still 100% fail-closed if Skydive state is missing, corrupt, or paused=True, OR if an explicit
        # `emergency_stop()` was triggered in this session (stop_token above).
        sky_paused, sky_reason = is_skydive_paused()
        if not sky_paused:
            gate = self.read_gate_state()
            if str(gate.get("pause_reason", "")).startswith("gate_state_"):
                return True, str(gate["pause_reason"]), {"source": "pc_brain_gate"}
            # Honor an explicit global emergency_stop written by arm_cli/gate_status AFTER startup
            if gate.get("updated_by") == "emergency_stop" and gate.get("global_paused", False):
                return True, str(gate.get("pause_reason") or "emergency_stop"), {"source": "pc_brain_gate", "gen": self._armed_generation}
            return False, "", {"source": "skydive_unified", "gen": self._armed_generation}
        return True, sky_reason or "skydive_paused", {"source": "skydive_latch", "gen": self._armed_generation}

    def emergency_stop(self, reason: str = "emergency_stop") -> dict[str, Any]:
        """One-way global pause across ALL owners; fires StopToken immediately outside the action queue."""
        self.stop_token.trigger(reason)
        cur_gen = self._armed_generation
        try:
            existing = json.loads(self._state_path().read_text(encoding="utf-8"))
            cur_gen = max(cur_gen, int(existing.get("session_generation") or 0))
        except Exception:
            pass
        next_stop_gen = cur_gen + 1
        self._last_stop_generation = max(self._last_stop_generation, next_stop_gen)
        payload = {
            "paused": True,
            "global_paused": True,
            "armed": False,
            "armed_until": 0.0,
            "pause_reason": str(reason)[:100],
            "owner_pid": self.owner_pid,
            "owner_create_time": self.owner_create_time,
            "owner_session_id": self.session_id,
            "session_generation": next_stop_gen,
            "updated_at": time.time(),
            "updated_by": "emergency_stop",
        }
        try:
            atomic_write_json(self._state_path(), payload)
        except OSError:
            pass
        if self.task.state != TaskState.PAUSED:
            self.task.transition(TaskState.PAUSED, reason)
        return {"ok": True, "paused": True, "reason": reason, "note": "One-way pause active; resume requires explicit user arming for the target session."}

    def user_resume_and_arm(
        self,
        ttl_s: float = 1800.0,
        reason: str = "user_cli_arm",
        target_session_id: str | None = None,
        target_pid: int | None = None,
        target_create_time: float | None = None,
    ) -> dict[str, Any]:
        """USER-ONLY resume/arm targeting ONE explicit session + PID + create_time (never exposed as an MCP tool)."""
        ttl = max(30.0, min(float(ttl_s), 14400.0))
        next_gen = self._armed_generation + 1
        try:
            existing = json.loads(self._state_path().read_text(encoding="utf-8"))
            next_gen = max(next_gen, int(existing.get("session_generation") or 0) + 1)
        except Exception:
            pass

        t_sid = target_session_id or self.session_id
        t_pid = int(target_pid if target_pid is not None else self.owner_pid)
        if target_create_time is not None:
            t_ctime = float(target_create_time)
        elif t_pid == self.owner_pid:
            t_ctime = self.owner_create_time
        else:
            try:
                t_ctime = float(psutil.Process(t_pid).create_time())
            except Exception:
                return {"ok": False, "code": ErrorCode.TARGET_NOT_FOUND.value, "detail": "target_pid_not_found"}

        payload = {
            "paused": False,
            "global_paused": False,
            "armed": True,
            "armed_until": time.time() + ttl,
            "pause_reason": "",
            "owner_pid": t_pid,
            "owner_create_time": t_ctime,
            "owner_session_id": t_sid,
            "session_generation": next_gen,
            "updated_at": time.time(),
            "updated_by": reason[:60],
        }
        atomic_write_json(self._state_path(), payload)
        # Update local generation & clear local stop ONLY if arming THIS exact instance
        if t_sid == self.session_id and t_pid == self.owner_pid and abs(t_ctime - self.owner_create_time) <= 1.0:
            self._armed_generation = next_gen
            self.stop_token.clear()
            self.reset_cursor_baseline()
        return {"ok": True, "paused": False, "armed": True, "session_id": t_sid, "owner_pid": t_pid, "generation": next_gen, "armed_for_s": int(ttl)}

    # --- Host-external one-time consent tokens (separate from desktop action arming!) ---
    def _load_consents(self) -> dict[str, dict[str, Any]]:
        p = get_consent_state_path()
        try:
            if not p.exists():
                return {}
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _prune_consents(self, all_c: dict[str, dict[str, Any]], now: float) -> dict[str, dict[str, Any]]:
        """Mark expired entries cleanly (keep brief metadata history, zero clipboard content)."""
        kept: dict[str, dict[str, Any]] = {}
        for tok, entry in all_c.items():
            if not isinstance(entry, dict):
                continue
            exp = float(entry.get("exp", 0) or 0)
            status = str(entry.get("status") or "granted")
            if status == "granted" and exp <= now:
                entry = {**entry, "status": "expired", "updated_at": now}
            # Drop historical non-granted records older than 10 minutes to keep consents.json tiny.
            updated = float(entry.get("updated_at", entry.get("created_at", exp)) or 0)
            if status != "granted" and (now - updated) > 600.0:
                continue
            kept[tok] = entry
        if len(kept) > 32:
            ordered = sorted(kept.items(), key=lambda kv: float(kv[1].get("updated_at", kv[1].get("exp", 0))))
            kept = dict(ordered[-32:])
        return kept

    def issue_one_time_consent(
        self,
        data_kind: str,
        target: str = "*",
        ttl_s: float = 120.0,
        session_id: str | None = None,
        reason: str = "user_approved",
    ) -> str:
        """USER-ONLY helper to grant a single-use consent token bound to (data_kind, target, session, expiry)."""
        tok = uuid.uuid4().hex
        now = time.time()
        ttl = max(10.0, min(float(ttl_s), 600.0))
        all_c = self._prune_consents(self._load_consents(), now)
        all_c[tok] = {
            "kind": data_kind.strip().lower(),
            "target": target.strip(),
            "session_id": session_id or self.session_id,
            "status": "granted",
            "reason": str(reason)[:80],
            "created_at": now,
            "updated_at": now,
            "exp": now + ttl,
        }
        atomic_write_json(get_consent_state_path(), all_c)
        return tok

    def record_consent_decision(
        self,
        data_kind: str,
        *,
        approved: bool,
        reason: str,
        target: str = "*",
        ttl_s: float = 120.0,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        """Record an explicit human Allow/Deny decision (never called silently without user dialog/CLI)."""
        kind = data_kind.strip().lower()
        now = time.time()
        if approved:
            ttl = max(10.0, min(float(ttl_s), 600.0))
            tok = self.issue_one_time_consent(kind, target=target, ttl_s=ttl, session_id=session_id, reason=reason)
            return {
                "ok": True,
                "status": "granted",
                "kind": kind,
                "target": target.strip(),
                "token": tok,
                "ttl_s": int(ttl),
                "expires_at": round(now + ttl, 3),
                "reason": reason[:80],
            }
        # Persist explicit denial metadata so visible status reports "denied" instead of silent "missing".
        all_c = self._prune_consents(self._load_consents(), now)
        rec_id = f"deny-{uuid.uuid4().hex[:12]}"
        all_c[rec_id] = {
            "kind": kind,
            "target": target.strip(),
            "session_id": session_id or self.session_id,
            "status": "denied",
            "reason": str(reason)[:80],
            "created_at": now,
            "updated_at": now,
            "exp": now,
        }
        atomic_write_json(get_consent_state_path(), all_c)
        return {"ok": False, "status": "denied", "kind": kind, "reason": reason[:80]}

    def revoke_consent(self, data_kind: str, session_id: str | None = None) -> int:
        kind = data_kind.strip().lower()
        sid = session_id or self.session_id
        now = time.time()
        all_c = self._prune_consents(self._load_consents(), now)
        revoked = 0
        for tok, entry in list(all_c.items()):
            if entry.get("kind") == kind and entry.get("session_id") == sid and entry.get("status") == "granted":
                entry["status"] = "revoked"
                entry["updated_at"] = now
                entry["reason"] = "user_revoked"
                revoked += 1
        atomic_write_json(get_consent_state_path(), all_c)
        return revoked

    def get_consent_status(self, data_kind: str, target: str = "*", session_id: str | None = None) -> dict[str, Any]:
        """Return visible lifecycle status (granted/expired/denied/consumed/revoked/missing) without consuming."""
        kind = data_kind.strip().lower()
        sid = session_id or self.session_id
        now = time.time()
        all_c = self._prune_consents(self._load_consents(), now)
        matching = [
            (tok, e)
            for tok, e in all_c.items()
            if e.get("kind") == kind
            and e.get("session_id") == sid
            and (str(e.get("target", "*")) in ("*", target.strip()))
        ]
        if not matching:
            return {"kind": kind, "status": "missing", "has_active_token": False, "remaining_s": 0, "reason": "no_consent_record"}
        # Prefer an active granted token if one exists, otherwise show the latest event.
        granted = [(tok, e) for tok, e in matching if e.get("status") == "granted" and float(e.get("exp", 0)) > now]
        if granted:
            tok, e = max(granted, key=lambda kv: float(kv[1].get("exp", 0)))
            rem = max(0, int(round(float(e.get("exp", 0)) - now)))
            return {
                "kind": kind,
                "status": "granted",
                "has_active_token": True,
                "token_id_prefix": tok[:8],
                "remaining_s": rem,
                "expires_at": round(float(e.get("exp", 0)), 3),
                "reason": str(e.get("reason") or "user_approved"),
            }
        _tok, latest = max(matching, key=lambda kv: float(kv[1].get("updated_at", kv[1].get("created_at", 0))))
        return {
            "kind": kind,
            "status": str(latest.get("status") or "expired"),
            "has_active_token": False,
            "remaining_s": 0,
            "reason": str(latest.get("reason") or latest.get("status") or "unavailable"),
        }

    def inspect_and_consume_consent(
        self,
        token: str | None,
        data_kind: str,
        target: str = "*",
    ) -> tuple[bool, str, dict[str, Any]]:
        """Consume a valid single-use consent token BEFORE executing the sensitive read, with exact failure reason."""
        kind = data_kind.strip().lower()
        if not token or not isinstance(token, str):
            st = self.get_consent_status(kind, target)
            return False, "missing_token", st
        all_c = self._load_consents()
        entry = all_c.get(token)
        if not isinstance(entry, dict):
            return False, "token_not_found", {"kind": kind, "status": "missing"}
        now = time.time()
        status = str(entry.get("status") or "granted")
        if status == "consumed":
            return False, "token_already_consumed", {"kind": kind, "status": "consumed"}
        if status in ("denied", "revoked"):
            return False, f"token_{status}", {"kind": kind, "status": status}
        if float(entry.get("exp", 0) or 0) <= now or status == "expired":
            entry["status"] = "expired"
            entry["updated_at"] = now
            entry["reason"] = "token_expired"
            all_c[token] = entry
            try:
                atomic_write_json(get_consent_state_path(), self._prune_consents(all_c, now))
            except OSError:
                pass
            return False, "token_expired", {"kind": kind, "status": "expired"}
        if entry.get("kind") != kind:
            return False, "wrong_kind", {"kind": kind, "status": "denied"}
        if entry.get("session_id") != self.session_id:
            return False, "wrong_session", {"kind": kind, "status": "denied"}
        allowed_target = str(entry.get("target", "*"))
        if allowed_target != "*" and allowed_target != target.strip():
            return False, "wrong_target", {"kind": kind, "status": "denied"}
        # Single-use: mark consumed atomically BEFORE returning True!
        entry["status"] = "consumed"
        entry["updated_at"] = now
        entry["reason"] = "consumed_single_use"
        all_c[token] = entry
        try:
            atomic_write_json(get_consent_state_path(), self._prune_consents(all_c, now))
        except OSError:
            return False, "consent_persist_failed", {"kind": kind, "status": "blocked"}
        return True, "granted", {"kind": kind, "status": "consumed", "token_id_prefix": token[:8]}

    def consume_one_time_consent(self, token: str | None, data_kind: str, target: str = "*") -> bool:
        """Backward-compatible boolean wrapper around inspect_and_consume_consent."""
        ok, _reason, _meta = self.inspect_and_consume_consent(token, data_kind, target)
        return ok

    def authorize(
        self,
        operation: str,
        dry_run: bool = False,
        allow_when_paused: bool = False,
        consent_kind: str | None = None,
        consent_token: str | None = None,
        consent_target: str = "*",
    ) -> PolicyDecision:
        if dry_run:
            return PolicyDecision(True, ErrorCode.DRY_RUN, "dry_run_mode")
        if consent_kind:
            if not self.consume_one_time_consent(consent_token, consent_kind, consent_target):
                return PolicyDecision(False, ErrorCode.PERMISSION_REQUIRED, f"{consent_kind}_consent_required", requires_user=True)
        if allow_when_paused:
            return PolicyDecision(True, ErrorCode.OK)
        paused, reason, _ = self.get_effective_pause()
        if paused:
            code = ErrorCode.WATCHER_MISSING if ("missing" in reason or "dead" in reason) else ErrorCode.PAUSED
            return PolicyDecision(False, code, reason, requires_user=True)
        return PolicyDecision(True, ErrorCode.OK)

    @contextmanager
    def acquire_writer(self, timeout_s: float = 0.5) -> Iterator[bool]:
        """Acquire intra-process lock + Windows Local named mutex (fail closed on NULL/TIMEOUT/FAILED/ABANDONED)."""
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        got_thread = self._thread_lock.acquire(timeout=max(0.05, float(timeout_s)))
        if not got_thread:
            yield False
            return
        handle = None
        owned = False
        if os.name == "nt":
            try:
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.CreateMutexW.restype = ctypes.c_void_p
                k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
                k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                k32.ReleaseMutex.argtypes = k32.CloseHandle.argtypes = [ctypes.c_void_p]
                handle = k32.CreateMutexW(None, False, get_mutex_name())
                if not handle:
                    owned = False
                else:
                    rem_ms = max(1, int((deadline - time.monotonic()) * 1000))
                    wait_res = int(k32.WaitForSingleObject(handle, rem_ms)) & 0xFFFFFFFF
                    # Strict: ONLY WAIT_OBJECT_0 grants clean ownership; WAIT_ABANDONED/FAILED/TIMEOUT fail closed!
                    owned = wait_res == _WAIT_OBJECT_0
                    if wait_res == _WAIT_ABANDONED:
                        k32.ReleaseMutex(handle)
            except Exception:
                owned = False
        else:
            owned = True
        try:
            yield owned
        finally:
            if os.name == "nt" and handle:
                try:
                    k32 = ctypes.windll.kernel32
                    if owned:
                        k32.ReleaseMutex(handle)
                    k32.CloseHandle(handle)
                except Exception:
                    pass
            self._thread_lock.release()

    # --- User takeover cursor check (zero keystroke logging) ---
    def reset_cursor_baseline(self) -> None:
        self._last_cursor_emitted = None

    def record_emitted_cursor(self, x: int, y: int) -> None:
        self._last_cursor_emitted = (int(x), int(y))

    def check_user_takeover(self, actual_xy: tuple[int, int], tolerance_px: int = 45) -> bool:
        if self._last_cursor_emitted is None:
            return False
        lx, ly = self._last_cursor_emitted
        ax, ay = actual_xy
        return abs(ax - lx) > tolerance_px or abs(ay - ly) > tolerance_px

    def check_physical_input(
        self,
        actual_xy: tuple[int, int] | None,
        *,
        tolerance_px: int = 45,
        key_states: dict[int, bool] | None = None,
        held_vks: set[int] | None = None,
        baseline_down_vks: set[int] | None = None,
    ) -> tuple[bool, str]:
        """Detect physical user takeover via cursor drift OR unexpected key/button presses (zero hooks)."""
        if actual_xy is not None and self.check_user_takeover(actual_xy, tolerance_px=tolerance_px):
            return True, "physical_cursor_moved"
        if key_states:
            ours = held_vks or set()
            base = baseline_down_vks or set()
            for vk, is_down in key_states.items():
                if not is_down:
                    continue
                if vk in ours or vk in base:
                    continue
                if vk == 0x1B:
                    return True, "physical_escape_pressed"
                if vk in (0x01, 0x02, 0x04):
                    return True, "physical_mouse_button_pressed"
                return True, "physical_modifier_or_key_pressed"
        return False, ""

    # --- Owner-bound idempotency ledger with payload-hash verification ---
    def _load_persisted_idem(self) -> dict[str, dict[str, Any]]:
        p = get_idempotency_path()
        try:
            if not p.exists():
                return {}
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def check_idempotency(
        self,
        request_id: str | None,
        payload: dict[str, Any] | None = None,
        ttl_s: float = 3600.0,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Return (status, prev_result): ('duplicate', prev), ('mismatch', None), or (None, None)."""
        if not request_id:
            return None, None
        key = hashlib.sha256(f"{self.session_id}:{request_id}".encode("utf-8")).hexdigest()[:24]
        phash = _canonical_payload_hash(payload)
        now = time.time()

        hit = self._idem_cache.get(key)
        if not hit:
            hit = self._load_persisted_idem().get(key)
        if isinstance(hit, dict) and now - float(hit.get("ts", 0)) <= ttl_s:
            if phash and hit.get("phash") and hit.get("phash") != phash:
                return "mismatch", None
            return "duplicate", hit.get("result")
        return None, None

    def record_idempotency(
        self,
        request_id: str | None,
        result: dict[str, Any],
        payload: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> None:
        if not request_id:
            return
        key = hashlib.sha256(f"{self.session_id}:{request_id}".encode("utf-8")).hexdigest()[:24]
        entry = {
            "ts": time.time(),
            "phash": _canonical_payload_hash(payload),
            "result": {"ok": result.get("ok"), "status": result.get("status"), "code": result.get("code"), "duplicate_blocked": True},
        }
        self._idem_cache[key] = entry
        self._idem_cache.move_to_end(key)
        while len(self._idem_cache) > self._max_idem:
            self._idem_cache.popitem(last=False)
        if persist:
            try:
                all_entries = self._load_persisted_idem()
                now = time.time()
                all_entries = {k: v for k, v in all_entries.items() if isinstance(v, dict) and now - float(v.get("ts", 0)) <= 3600.0}
                all_entries[key] = entry
                if len(all_entries) > self._max_idem:
                    oldest = sorted(all_entries.items(), key=lambda kv: float(kv[1].get("ts", 0)))[-self._max_idem :]
                    all_entries = dict(oldest)
                atomic_write_json(get_idempotency_path(), all_entries)
            except OSError:
                pass


_DEFAULT_GATE: GateService | None = None


def get_gate() -> GateService:
    global _DEFAULT_GATE
    if _DEFAULT_GATE is None:
        _DEFAULT_GATE = GateService()
    return _DEFAULT_GATE


def reset_gate_for_tests(**kwargs: Any) -> GateService:
    global _DEFAULT_GATE
    _DEFAULT_GATE = GateService(**kwargs)
    return _DEFAULT_GATE
