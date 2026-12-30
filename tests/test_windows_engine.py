"""Transport and UIA integration using a private test window. Never inject live input."""
import os
import time

import pytest

from pc_brain import windows_engine as native

pytestmark = pytest.mark.skipif(os.name != "nt" or not native.EXE.exists(), reason="build the Windows worker")


def test_native_session_and_preview():
    assert native.view.ready() and native.actuator.ready()
    assert native.view.call("browser", hwnd=0, pid=0)["code"] == "TARGET_CHANGED"
    assert native.actuator.call("browser", hwnd=0, pid=0)["code"] == "INVALID_OPERATION"
    info = native.actuator.call("emit", kind="char", ch="🚀", hwnd=0, preview=True)
    assert info == {"ok": True, "count": 4, "size": 40}
    assert native.actuator.call("emit", kind="mouse", hwnd=0, preview=True,
                                flags=0xc001, x=0, y=65535, data=0)["count"] == 1
    assert native.actuator.call("emit", kind="vk", hwnd=0, up=False, vk=65)["sent"] == 0
    assert native.view.call("emit", kind="char", hwnd=0, preview=True)["code"] == "INVALID_OPERATION"
    generation = native.actuator.generation
    native.actuator.close()
    assert native.actuator.call("ping", generation=generation) is None
    assert native.actuator.ready()
    assert native.actuator.generation != generation


def test_native_reads_private_controls_no_password():
    import win32con as c
    import win32gui as ui
    from concurrent.futures import ThreadPoolExecutor

    # Transparent, non-activating fixture. Only read this process's own test window.
    root = ui.CreateWindowEx(c.WS_EX_NOACTIVATE | c.WS_EX_TOOLWINDOW | c.WS_EX_LAYERED, "STATIC",
                             "Jarvis UIA test", c.WS_POPUP, 30, 30, 360, 150, 0, 0, 0, None)
    try:
        ui.SetLayeredWindowAttributes(root, 0, 1, c.LWA_ALPHA)
        child = ui.CreateWindow("BUTTON", "Inspect fixture", c.WS_VISIBLE | c.WS_CHILD,
                                5, 5, 180, 50, root, 100, 0, None)
        ui.CreateWindow("EDIT", "do-not-return", c.WS_VISIBLE | c.WS_CHILD | c.ES_PASSWORD,
                        5, 70, 180, 30, root, 101, 0, None)
        ui.ShowWindow(root, c.SW_SHOWNOACTIVATE)
        def scan():
            return native.view.call("scan", pid=os.getpid(), hwnd=root, timeout=4)
        def receive(pool):
            future = pool.submit(scan)
            while not future.done():
                ui.PumpWaitingMessages()
                time.sleep(0.002)
            return future.result()
        with ThreadPoolExecutor(1) as pool:
            reply = receive(pool)
            assert reply and reply["ok"], (reply, native.view.error)
            assert any(r["name"] == "Inspect fixture" for r in reply["rows"]), reply
            assert "do-not-return" not in str(reply)
            assert reply["revision"] >= 0
            ui.SetWindowText(child, "Updated fixture")
            for _ in range(30):
                ui.PumpWaitingMessages()
                if native.view.call("revision")["revision"] != reply["revision"]:
                    break
                time.sleep(0.01)
            assert native.view.call("revision")["revision"] != reply["revision"]
            assert any(r["name"] == "Updated fixture" for r in receive(pool)["rows"])
    finally:
        ui.DestroyWindow(root)
        native.view.close()
