"""Time the local command runner with a real clock, fake UIA, and fake input."""
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import conftest  # Isolate state, mutex and overlay before importing pc_brain.
from test_browser_controls import Controls
from pc_brain.adapters import SystemClock
from pc_brain.input_control import mouse_action


def sample(command, count=15):
    elapsed, sizes = [], []
    with tempfile.TemporaryDirectory(dir=conftest._ROOT) as tmp, pytest.MonkeyPatch.context() as patch:
        b = Controls(Path(tmp), patch)
        b.ad.clock = SystemClock()
        for i in range(count):
            b.w.cursor = (100, 100)
            b.address = "https://www.youtube.com/"
            b.title = "YouTube"
            start = time.perf_counter()
            if command == "pointer":
                result = mouse_action("move", 580, 100, adapters=b.ad, gate=b.g)
            else:
                result = b.run(command)
            elapsed.append((time.perf_counter() - start) * 1000)
            assert result["ok"], result.get("code")
            sizes.append(len(json.dumps(result, separators=(",", ":"), ensure_ascii=False).encode()))
        assert not b.cap.calls and not b.launch.calls
        if command.startswith("youtube"):
            assert b.submit_count == count
    print(f"{command:29} {count} runs, median {statistics.median(elapsed):.2f} ms, "
          f"median result {statistics.median(sizes)} bytes")


if __name__ == "__main__":
    print("Real Windows clock, simulated browser and input. No live actions or network.")
    for task in ("pointer", "browser map in Brave", "locate field Search", "youtube new songs in Brave"):
        sample(task)
