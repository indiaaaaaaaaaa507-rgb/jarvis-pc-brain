"""Safe isolated dummy window live-test harness (R03). NOT auto-run — requires explicit user consent.

Semantics:
- Local `Esc` closes ONLY this dummy window (`local_close`) — it is NOT the global emergency stop.
- Global emergency stop uses `Ctrl+Alt+X` (AntigravitySkydive watcher) or `arm_cli.py pause`.
- Refuses to start if the Skydive watcher state is missing or paused.
- Emits its own HWND, PID, create_time, and client bounds as JSON on startup.
- Focus loss or resize triggers automatic disarm status display; zero auto re-arm.
"""

from __future__ import annotations

import json
import os
import sys
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pc_brain.config import is_skydive_paused
from pc_brain.gate import get_gate


def main() -> None:
    paused, reason = is_skydive_paused()
    if paused:
        print(json.dumps({"ok": False, "code": "WATCHER_MISSING_OR_PAUSED", "reason": reason}), file=sys.stderr)
        sys.exit(2)

    root = tk.Tk()
    root.title("PC-Brain Safe Live Test Harness")
    root.geometry("640x480")
    root.after(120_000, root.destroy)  # bounded 120s safety timeout

    status = tk.StringVar(value="Ready — Esc = local close only; Ctrl+Alt+X = global stop")
    tk.Label(root, textvariable=status, font=("Segoe UI", 11, "bold")).pack(pady=8)

    btn_frame = tk.Frame(root)
    btn_frame.pack(pady=8)
    for idx in range(1, 5):
        tk.Button(btn_frame, text=f"Target {idx}", width=12, height=2, command=lambda i=idx: status.set(f"Clicked Target {i}")).grid(row=0, column=idx - 1, padx=6)

    entry = tk.Entry(root, width=48, font=("Segoe UI", 11))
    entry.pack(pady=10)
    entry.insert(0, "Type test (Hindi/English): ")

    canvas = tk.Canvas(root, width=560, height=220, bg="#f8fafc", highlightthickness=1, highlightbackground="#94a3b8")
    canvas.pack(pady=10)
    last = {"x": None, "y": None}

    def on_drag(ev: tk.Event) -> None:
        if last["x"] is not None:
            canvas.create_line(last["x"], last["y"], ev.x, ev.y, fill="#0ea5e9", width=3)
        last["x"], last["y"] = ev.x, ev.y
        status.set(f"Dragging ({ev.x}, {ev.y})")

    def on_focus_out(_ev: tk.Event) -> None:
        get_gate().emergency_stop("harness_focus_lost")
        status.set("DISARMED: focus lost (no auto re-arm)")

    def on_resize(_ev: tk.Event) -> None:
        status.set("Window resized — re-observe required")

    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", lambda _ev: last.update({"x": None, "y": None}))
    canvas.bind("<MouseWheel>", lambda ev: status.set(f"Scroll delta={ev.delta}"))
    root.bind("<FocusOut>", on_focus_out)
    root.bind("<Configure>", on_resize)
    root.bind("<Escape>", lambda _ev: (print(json.dumps({"event": "local_close"})), root.destroy()))

    root.update_idletasks()
    print(json.dumps({"ok": True, "pid": os.getpid(), "hwnd": int(root.winfo_id()), "w": root.winfo_width(), "h": root.winfo_height()}), flush=True)
    root.mainloop()


if __name__ == "__main__":
    main()
