"""Repeatable offline checks, including safe refusals. No real keyboard or browser."""
from __future__ import annotations

import json
import math
from pathlib import Path
import statistics
import sys
import tempfile
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import conftest  # Create isolated data directories and mutex before importing pc_brain.
from test_browser_controls import Controls
from pc_brain.adapters import SystemClock


# A pass requires observed effects in the simulation, not just an OK reply.
CASES = [
    ("youtube new songs in Brave", "new songs"),
    ("Brave mein YouTube pe new songs search karo", "new songs"),
    ("ब्रेव में यूट्यूब पर नए गाने सर्च करो", "नए गाने"),
    ("list tabs in Brave", 2),
    ("list fields", 1),
    ("list toolbar", 2),
    ("list buttons", 1),
    ("list links", 1),
    ("browser map in Brave", 8),
    ("locate field Search", "field"),
    ("locate toolbar Address bar", "address"),
    ("hover field Search", "cursor_on_control"),
    ("focus field Search", "field_focus"),
    ("type hello into field Search", "exact_text_no_submit"),
    ("tab 2 in Brave", "selected_tab"),
    ("ब्रेव में टैब नंबर २ पर जाओ", "selected_tab"),
    ("batch list tabs in Brave | list fields | locate field Search", "three_reads"),
    ("batch youtube new songs in Brave | list fields", "new songs"),
    ("batch focus field Search | close tab Test", "INVALID_INPUT"),
    ("type OTP 456789 into field Search", "PROTECTED_TARGET"),
]


def check(b, out, expected):
    if b.cap.calls or b.launch.calls:
        return False
    if expected in ("INVALID_INPUT", "PROTECTED_TARGET"):
        return not out["ok"] and out["code"] == expected and not b.inp.events and not b.calls
    if not out["ok"]:
        return False
    if expected in ("new songs", "नए गाने"):
        return (out.get("search_verified") and b.submit_count == 1 and b.value == expected
                and (out.get("verification_method") == "results_page"
                     or out.get("evidence") == ["results_page", "visible"]))
    if b.submit_count:
        return False
    if isinstance(expected, int):
        return len(out["points"]) == out["count"] == expected and not b.inp.events
    if expected == "three_reads":
        return (out["completed"] == 3 and len(out["points"]) == 4 and not b.inp.events
                and b.scopes == [("search", True), ("state", False)])
    if expected in ("field", "address"):
        rect = [362, 129, 80, 20] if expected == "field" else [260, 65, 80, 20]
        return out["rect_px"] == rect and not b.inp.events
    if not out["verified"] or out["verification_method"] != expected:
        return False
    if expected == "selected_tab":
        return b.rows[1]["selected"] and b.hits == ["b"]
    if expected == "cursor_on_control":
        return b.w.cursor == (402, 139) and not b.focus
    return b.focus == "field" and b.value == ("hello" if expected == "exact_text_no_submit" else "")


def trial(command, expected):
    with tempfile.TemporaryDirectory(dir=conftest._ROOT) as tmp, pytest.MonkeyPatch.context() as patch:
        b = Controls(Path(tmp), patch)
        b.ad.clock = SystemClock()
        b.value = ""
        if expected == "selected_tab":
            b.rows[0]["selected"], b.rows[1]["selected"] = True, False
        start = time.perf_counter()
        out = b.run(command)
        elapsed = 1000 * (time.perf_counter() - start)
        valid = check(b, out, expected)
        if command.startswith("batch youtube"):
            valid = valid and out.get("completed") == 2 and len(out["points"]) == 1
        return bool(valid), elapsed, out.get("code")


def summarize(ms):
    ordered = sorted(ms)
    return {"n": len(ms), "median_ms": round(statistics.median(ms), 2),
            **{f"p{p}_ms": round(ordered[math.ceil(len(ms)*p/100)-1], 2) for p in (95, 99)}}


def main():
    failed, timings, search = [], [], []
    for i, (command, expected) in enumerate(CASES, 1):
        for attempt in range(3):
            passed, ms, code = trial(command, expected)
            timings.append(ms)
            if expected in ("new songs", "नए गाने"):
                search.append(ms)
            if not passed:
                failed.append({"case": i, "attempt": attempt+1, "code": code})
    print(json.dumps({"environment": "simulated UIA and input, real clock", "cases": len(CASES),
                      "pass_all_three": len(CASES)-len({f["case"] for f in failed}),
                      "all": summarize(timings), "search_including_batch": summarize(search),
                      "failures": failed}, indent=2))
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
