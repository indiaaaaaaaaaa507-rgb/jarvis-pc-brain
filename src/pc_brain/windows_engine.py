"""Local .NET bridge. One bounded RPC at a time per worker, no global service."""
from __future__ import annotations

import atexit
import ctypes
import json
import os
from pathlib import Path
import queue
import struct
import subprocess
import threading
import time
import uuid

EXE = Path(__file__).resolve().parents[2] / "native/bin/Release/net9.0-windows/Jarvis.Windows.Browser.exe"


def _reader(stream, responses, pending):
    def exact(n):
        buf = bytearray()
        while len(buf) < n:
            chunk = stream.read(n - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return buf

    try:
        while pending.wait():
            pending.clear()
            if stream.closed:
                break
            n, = struct.unpack("<I", exact(4))
            if not 0 < n <= 2_000_000:
                raise ValueError
            responses.put(json.loads(exact(n)))
    except (OSError, EOFError, ValueError):
        responses.put(None)


class Worker:
    def __init__(self, role):
        self.role = role
        self.lock = threading.RLock()
        self.proc = self.stream = None
        self.retry_after = 0.0
        self.generation = 0
        self.error = None

    def close(self):
        with self.lock:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=1)
            if self.stream:
                self.stream.close()
                if hasattr(self, "pending"):
                    self.pending.set()
            self.proc = self.stream = None

    def _connect(self):
        import msvcrt
        name = uuid.uuid4().hex
        self.proc = subprocess.Popen([str(EXE), name, str(os.getpid()), self.role],
                                     creationflags=subprocess.CREATE_NO_WINDOW,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 1.8
        while True:
            try:
                self.stream = open("\\\\.\\pipe\\Jarvis-" + name, "r+b", buffering=0)
                break
            except FileNotFoundError:
                if self.proc.poll() is not None or time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        pid = ctypes.c_ulong()
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(self.stream.fileno()))
        if not ctypes.windll.kernel32.GetNamedPipeServerProcessId(handle, ctypes.byref(pid)) or pid.value != self.proc.pid:
            raise OSError("unexpected pipe peer")
        self.responses = queue.SimpleQueue()
        self.pending = threading.Event()
        threading.Thread(target=_reader, args=(self.stream, self.responses, self.pending), daemon=True).start()
        self.generation += 1

    def call(self, op, *, timeout=0.8, generation=None, **data):
        if os.name != "nt" or os.getenv("JARVIS_WINDOWS_ENGINE", "auto").lower() in ("off", "python"):
            return None
        with self.lock:
            if generation is not None and (self.stream is None or generation != self.generation):
                return None  # Never reconnect to replay an input event.
            if time.monotonic() < self.retry_after or not EXE.is_file():
                return None
            allow_reconnect = self.role == "view" and op != "emit" and generation is None
            for attempt in range(2 if allow_reconnect else 1):
                reused = self.stream is not None
                try:
                    if self.stream is None:
                        self._connect()
                    raw = json.dumps({"op": op, **data}, separators=(",", ":")).encode()
                    if len(raw) > 4096 or self.stream.write(struct.pack("<I", len(raw)) + raw) != len(raw) + 4:
                        raise OSError("short pipe write")
                    self.pending.set()  # Windows serializes synchronous reads and writes on a pipe handle.
                    response = self.responses.get(timeout=timeout)
                    if not isinstance(response, dict):
                        raise OSError("no response")
                    self.error = None
                    return response
                except (OSError, queue.Empty, ValueError, subprocess.TimeoutExpired) as exc:
                    self.error = "timeout" if isinstance(exc, queue.Empty) else type(exc).__name__
                    self.close()
                    if allow_reconnect and reused and attempt == 0 and not isinstance(exc, queue.Empty):
                        continue
                    self.retry_after = time.monotonic() + 4
                    return None

    def ready(self):
        reply = self.call("ping")
        return bool(reply and reply.get("role") == self.role and reply.get("version") == 1)


view, actuator = Worker("view"), Worker("input")
atexit.register(view.close)
atexit.register(actuator.close)


def diagnostics():
    return {"built": EXE.is_file(), "engine": ".NET", "view": view.ready(),
            "input": actuator.ready(), "errors": [w.error for w in (view, actuator) if w.error]}


class NativeInput:
    """Called only from existing guarded actions. Release on failure, never replay a press."""
    def __init__(self, target, fallback):
        self.target, self.fallback = target, fallback
        self.generation = actuator.generation
        self.ticks = ctypes.windll.kernel32.GetTickCount64
        self.ticks.restype = ctypes.c_ulonglong

    def _emit(self, kind, **data):
        reply = actuator.call("emit", kind=kind, hwnd=self.target, expires=self.ticks() + 150,
                              timeout=0.35, generation=self.generation, **data)
        if reply is None:
            return None
        return int(reply.get("sent", 0)) if reply.get("ok") else 0

    def send_mouse_raw(self, flags, x=None, y=None, data=0):
        from .coords import physical_to_normalized
        dx = dy = 0
        if x is not None and y is not None:
            dx, dy = physical_to_normalized(x, y, self.fallback._ad.win32.get_virtual_desktop())
            flags |= 0xC001
        result = self._emit("mouse", flags=flags, x=dx, y=dy, data=data)
        if not result and flags in (4, 16, 64):
            return self.fallback.send_mouse_raw(flags)
        if result is None and flags in (2, 8, 32):
            self.fallback.send_mouse_raw(flags * 2)
        return result or 0

    def send_vk(self, vk, keyup=False):
        result = self._emit("vk", vk=vk, up=keyup)
        if not result and keyup:
            return self.fallback.send_vk(vk, True)
        if result is None:
            self.fallback.send_vk(vk, True)
        return result or 0

    def send_unicode_char(self, ch):
        return self._emit("char", ch=ch) or 0
