"""One foreground browser, one writer, bounded work, no generated code or action retries."""
from __future__ import annotations

from contextlib import nullcontext
import os
from time import perf_counter
from uuid import uuid4

from . import security_guard
from .adapters import default_adapters
from .batch_ledger import checkpoint
from .browser_controls import _act, _summary, narrow_view
from .browser_session import BrowserSession, Interrupted, guarded
from .tasks import parse
from .visible_search import VisibleSearch

READ = {"browser_map", "browser_locate"}
SEARCH = {"youtube", "google"}
ALLOWED = READ | SEARCH | {"browser_hover", "browser_focus", "browser_type", "browser_switch", "browser_index"}
MAX_STEPS = 8


def _plan(steps):
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise Interrupted("INVALID_INPUT", "Use 1–8 browser steps.")
    result = []
    names = set()
    for n, text in enumerate(steps):
        if (not isinstance(text, str) or not 1 <= len(text) <= 512
                or any(ord(c) < 32 or ord(c) == 127 for c in text)):
            raise Interrupted("INVALID_INPUT", "Use one short line per step.")
        if security_guard.TAGS.search(text):
            raise Interrupted("PROTECTED_TARGET", "Hidden characters in batch command.")
        t = parse(" ".join(text.split()))
        if not t or t.kind not in ALLOWED:
            raise Interrupted("INVALID_INPUT", f"Unsupported batch step {n+1}. No steps run.")
        if security_guard.sensitive(t.text) or security_guard.sensitive(t.value):
            raise Interrupted("PROTECTED_TARGET", "Sensitive value or hidden characters.")
        if (not t.value or len(t.value) > (200 if t.kind in SEARCH else 240) or len(t.text) > 200
                or (n and t.kind in SEARCH | {"browser_switch", "browser_index"})
                or (t.kind == "browser_type" and n != len(steps)-1)):
            raise Interrupted("INVALID_INPUT", "Search or switch only first. A draft must be last.")
        if t.target:
            names.add(t.target)
        result.append(t)
    if len(names) > 1:
        raise Interrupted("INVALID_INPUT", "Use one browser per batch.")
    return result, next(iter(names), "auto")


def run_batch(steps, *, dry_run=False, request_id=None, adapters=None, gate=None):
    from .gate import get_gate
    start = perf_counter()
    try:
        plan, browser = _plan(steps)
    except Interrupted as err:
        return {"ok": False, "code": err.code, "detail": err.reason, "completed": 0}
    if request_id is not None and (not isinstance(request_id, str) or not 1 <= len(request_id.strip()) <= 128):
        return {"ok": False, "code": "INVALID_INPUT", "detail": "Invalid batch request ID."}
    if dry_run:
        return {"ok": True, "code": "DRY_RUN", "browser": browser, "plan": [t.kind for t in plan]}

    g, ad = gate or get_gate(), adapters or default_adapters()
    search = plan[0].kind in SEARCH
    flow = (VisibleSearch(plan[0].kind, plan[0].value, browser, ad, g) if search
            else BrowserSession(browser, ad, g))
    writes = any(t.kind not in READ for t in plan)
    request = request_id or uuid4().hex
    evidence, observations = [], []
    detail = any(not narrow_view(t) for t in plan if t.kind not in SEARCH)
    scope = "map" if detail else "search"

    def execute():
        page = None
        anchor = None
        # Readers can share a single snapshot within a contiguous observation group.
        # Mutations always reacquire a fresh tree and go through the live hit test.
        if writes:
            flow.stage = "reserve_batch"
        context = checkpoint(request, plan) if writes else nullcontext(None)
        with context as record:
            if not search:
                flow.stage = "focus_browser"
                flow.focus()
            for index, task in enumerate(plan, 1):
                flow.stage = f"step_{index}"
                if record:
                    record("dispatched", index, index - 1)
                if task.kind in SEARCH:
                    method = flow.run()
                    # Preserve the exact tab verified by the search, even if another
                    # tab has identical results for this query.
                    anchor = flow.results_page
                    # A full search read already contains tabs and fields. Reuse
                    # only for adjacent observations with a final live state check.
                    if len(plan) > 1 and not detail and anchor.get("rows"):
                        page = anchor
                    evidence.append(method)
                    continue
                flow.check()
                if g.check_user_takeover(flow.win.get_cursor_pos()):
                    raise Interrupted("PHYSICAL_INPUT", "Pointer moved between steps.")
                reading = task.kind in READ
                if page is None or not reading:
                    page = flow.read(scope, reuse=reading and not writes)
                    if anchor and (page["tab"] != anchor["tab"] or page["address"] != anchor["address"]):
                        raise Interrupted("TARGET_CHANGED", "Page or tab changed between steps.")
                    anchor = page
                if task.kind == "browser_map":
                    res = _summary(page, task)
                else:
                    res = _act(flow, page, task)
                if reading:
                    observations.append({"step": index, "count": res.get("count", 1),
                                         "points": res["points"][:4]})
                    evidence.append("visible")
                else:
                    if not res.get("verified"):
                        raise Interrupted("UNKNOWN_OUTCOME", "Unverified action. Stopped.")
                    evidence.append(res["verification_method"])
                    page = None
                    if task.kind in ("browser_switch", "browser_index"):
                        anchor = flow.last_selection
                        if index < len(plan) and not detail and anchor.get("rows"):
                            page = anchor
            flow.check()
            if page is not None and len(plan) > 1:
                # Return grouped observations only if the tab and URL are still current.
                current = flow.read("state")
                if current["tab"] != anchor["tab"] or current["address"] != anchor["address"]:
                    raise Interrupted("TARGET_CHANGED", "Page changed during the batch.")
            if record:
                record("done", len(plan), len(plan))
        return {"ok": True, "code": "OK", "verified": True}

    # The request is reserved in the durable ledger inside the same writer lock.
    out = guarded(flow, None, {}, execute)
    out.update(completed=len(evidence), evidence=evidence, elapsed_ms=round(1000*(perf_counter()-start), 2))
    if not out.get("ok"):
        out["verified"] = False
        if out.get("code") == "DUPLICATE_BLOCKED":
            out["duplicate_blocked"] = True
    elif observations:
        out.update(observations=observations, untrusted=True)
    if writes and not request_id:
        out["request_id"] = request
    if search:
        out["search_verified"] = bool(evidence)
        out["submit_attempted"] = flow.submitted
        if os.environ.get("JARVIS_SEARCH_TIMING") == "1" and flow.timing:
            out["timings_ms"] = flow.timing
    return out
