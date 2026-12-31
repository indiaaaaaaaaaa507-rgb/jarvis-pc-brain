"""Replaceable protocol adapters so PC-Brain can be tested without touching the real desktop."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import hashlib
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Protocol

from .config import enable_dpi_awareness
from .coords import MonitorGeometry

user32 = ctypes.windll.user32 if os.name == "nt" else None


class ClockAdapter(Protocol):
    def now(self) -> float: ...
    def monotonic(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def now(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class Win32Adapter(Protocol):
    def get_foreground_hwnd(self) -> int: ...
    def get_window_title(self, hwnd: int) -> str: ...
    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]: ...  # x, y, w, h
    def get_client_rect_screen(self, hwnd: int) -> tuple[int, int, int, int]: ...  # x, y, w, h
    def get_window_pid_and_start(self, hwnd: int) -> tuple[int, float]: ...
    def get_window_process_name(self, pid: int) -> str: ...
    def is_window_valid(self, hwnd: int) -> bool: ...
    def is_window_visible(self, hwnd: int) -> bool: ...
    def is_window_minimized(self, hwnd: int) -> bool: ...
    def get_dpi_for_hwnd(self, hwnd: int) -> int: ...
    def window_from_point(self, x: int, y: int) -> int: ...
    def get_cursor_pos(self) -> tuple[int, int]: ...
    def find_hwnd_by_title(self, title_or_hwnd: str) -> int | None: ...
    def get_virtual_desktop(self) -> tuple[int, int, int, int]: ...  # vx, vy, vw, vh
    def is_focused_password_field(self) -> bool: ...


def browser_window(ad, hwnd):
    """Disable implicit image fallbacks for browser and unidentified windows."""
    if not hwnd:
        return True
    pid, _ = ad.win32.get_window_pid_and_start(hwnd)
    exe = ad.win32.get_window_process_name(pid).casefold().removesuffix(".exe")
    return exe in ("", "chrome", "brave", "msedge", "firefox", "vivaldi", "opera", "chromium")


def choose_window(query: str, candidates: list[tuple[int, str, str]]) -> int | None:
    """Prefer an exact app identity over a mention inside a document title."""
    q = query.strip().casefold().removesuffix(".exe")
    ranked = []
    app_processes = {
        "antigravity": {"antigravity"}, "antigravity ide": {"antigravity ide", "antigravityide"},
        "chrome": {"chrome"}, "google chrome": {"chrome"}, "notepad": {"notepad"},
        "telegram": {"telegram"}, "brave": {"brave"}, "edge": {"msedge"}, "msedge": {"msedge"},
        "firefox": {"firefox"}, "powerpoint": {"powerpnt"}, "word": {"winword"},
        "paint": {"mspaint", "paint"}, "explorer": {"explorer"}, "excel": {"excel"},
    }
    for hwnd, title, process in candidates:
        title = title.strip().casefold()
        exe = process.casefold().removesuffix(".exe")
        if q in app_processes and exe not in app_processes[q]:
            continue
        if exe == q or q in app_processes:
            # Ignore Chromium's transient "Restore pages?" bubble when a real window exists.
            score = 0 if title in ("restore pages?", "पृष्ठ पुनर्स्थापित करें?") else 4
        elif title == q:
            score = 3
        elif title.endswith((" - " + q, " — " + q, " – " + q)):
            score = 2
        elif q and q in title and not (q == "antigravity" and "antigravity ide" in title):
            score = 1
        else:
            continue
        ranked.append((score, hwnd))
    if not ranked:
        return None
    best = max(score for score, _ in ranked)
    winners = [hwnd for score, hwnd in ranked if score == best]
    return winners[0] if len(winners) == 1 else None


class RealWin32Adapter:
    def printable_keys(self, hwnd, text):
        """Translate printable text for the target layout. Never produce shortcuts."""
        import win32process

        thread, _ = win32process.GetWindowThreadProcessId(hwnd)
        get_layout = user32.GetKeyboardLayout
        get_layout.restype = wintypes.HANDLE
        layout = get_layout(thread)
        if not layout:
            return None
        caps = bool(user32.GetKeyState(0x14) & 1)
        keys = {}
        for char in set(text):
            code = user32.VkKeyScanExW(ctypes.c_wchar(char), wintypes.HANDLE(layout)) & 0xffff
            vk, flags = code & 255, code >> 8
            if flags not in (0, 1) or not (vk == 32 or 48 <= vk <= 57 or 65 <= vk <= 90
                                          or 186 <= vk <= 192 or 219 <= vk <= 222):
                return None
            shift = bool(flags) != (caps and char.isalpha())
            keys[char] = (0x10, vk) if shift else (vk,)
        return keys

    def focus_window_root(self, hwnd, pid, still_safe):
        """Request focus on this top-level window only, never a page element."""
        from pywinauto.uia_defines import IUIA

        root = IUIA().iuia.ElementFromHandle(hwnd)
        if (root and root.CurrentNativeWindowHandle == hwnd and root.CurrentProcessId == pid
                and root.CurrentIsEnabled and not root.CurrentIsOffscreen and still_safe()):
            root.SetFocus()

    def app_running(self, executable: str) -> bool:
        """Treat indeterminate process enumeration as busy rather than launch twice."""
        import psutil
        try:
            return any((p.info.get("name") or "").casefold() == executable.casefold()
                       for p in psutil.process_iter(["name"]))
        except (OSError, psutil.Error):
            return True

    def clipboard_sequence(self) -> int | None:
        return user32.GetClipboardSequenceNumber() or None

    def set_empty_editor(self, hwnd, runtime_id, text, can_write):
        """One UIA ValuePattern write to an empty, focused editor only. Never send Enter."""
        from pywinauto.uia_defines import IUIA

        ui = IUIA()
        field = ui.iuia.GetFocusedElement()
        if (not field or field.CurrentIsPassword or field.CurrentControlType not in (50004, 50030)
                or not field.CurrentIsEnabled or not field.CurrentHasKeyboardFocus
                or ".".join(map(str, field.GetRuntimeId())) != runtime_id):
            return False
        pattern = field.GetCurrentPattern(10002)
        if not pattern:
            return False
        value = pattern.QueryInterface(ui.UIA_dll.IUIAutomationValuePattern)
        if (value.CurrentIsReadOnly or value.CurrentValue != "" or not can_write()
                or self.get_foreground_hwnd() != hwnd or not field.CurrentHasKeyboardFocus):
            return False
        value.SetValue(text)
        return True

    def get_foreground_hwnd(self) -> int:
        import win32gui

        return int(win32gui.GetForegroundWindow() or 0)

    def get_window_title(self, hwnd: int) -> str:
        import win32gui

        if not hwnd or not win32gui.IsWindow(hwnd):
            return ""
        return win32gui.GetWindowText(hwnd).strip()

    def get_window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        import win32gui

        l, t, r, b = win32gui.GetWindowRect(hwnd)
        return int(l), int(t), int(r - l), int(b - t)

    def get_client_rect_screen(self, hwnd: int) -> tuple[int, int, int, int]:
        import win32gui

        try:
            l, t, r, b = win32gui.GetClientRect(hwnd)
            sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
            return int(sx), int(sy), int(r - l), int(b - t)
        except Exception:
            return self.get_window_rect(hwnd)

    def get_window_pid_and_start(self, hwnd: int) -> tuple[int, float]:
        import psutil
        import win32process

        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            p = psutil.Process(pid)
            return int(pid), float(p.create_time())
        except Exception:
            return 0, 0.0

    def get_window_process_name(self, pid: int) -> str:
        import psutil

        try:
            return psutil.Process(pid).name()
        except Exception:
            return ""

    def is_window_valid(self, hwnd: int) -> bool:
        import win32gui

        return bool(hwnd and win32gui.IsWindow(hwnd))

    def is_window_visible(self, hwnd: int) -> bool:
        import win32gui

        return bool(hwnd and win32gui.IsWindowVisible(hwnd))

    def is_window_minimized(self, hwnd: int) -> bool:
        import win32gui

        return bool(hwnd and win32gui.IsIconic(hwnd))

    def get_dpi_for_hwnd(self, hwnd: int) -> int:
        try:
            dpi = int(user32.GetDpiForWindow(hwnd))
            return dpi if dpi > 0 else 96
        except Exception:
            return 96

    def window_from_point(self, x: int, y: int) -> int:
        try:
            pt = wintypes.POINT(int(x), int(y))
            hwnd = int(user32.WindowFromPoint(pt) or 0)
            if not hwnd:
                return 0
            # Resolve top-level root owner/ancestor (GA_ROOT = 2)
            root = int(user32.GetAncestor(hwnd, 2) or hwnd)
            return root
        except Exception:
            return 0

    def get_cursor_pos(self) -> tuple[int, int]:
        enable_dpi_awareness()
        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def find_hwnd_by_title(self, title_or_hwnd: str) -> int | None:
        import psutil
        import win32gui
        import win32process

        raw = (title_or_hwnd or "").strip()
        if not raw:
            return None
        if raw.isdigit():
            h = int(raw)
            return h if win32gui.IsWindow(h) else None

        candidates = []

        def _cb(hwnd: int, _extra: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            t = win32gui.GetWindowText(hwnd).strip()
            if not t:
                return True
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                pname = psutil.Process(pid).name()
            except (OSError, psutil.Error):
                pname = ""
            candidates.append((hwnd, t, pname))
            return True

        win32gui.EnumWindows(_cb, None)
        return choose_window(raw, candidates)

    def get_virtual_desktop(self) -> tuple[int, int, int, int]:
        enable_dpi_awareness()
        return (
            int(user32.GetSystemMetrics(76)),  # SM_XVIRTUALSCREEN
            int(user32.GetSystemMetrics(77)),  # SM_YVIRTUALSCREEN
            max(1, int(user32.GetSystemMetrics(78))),  # SM_CXVIRTUALSCREEN
            max(1, int(user32.GetSystemMetrics(79))),  # SM_CYVIRTUALSCREEN
        )

    def is_focused_password_field(self) -> bool:
        info = self.get_focused_element_info()
        return bool(info and info.get("is_password"))

    def get_monitors(self) -> list[MonitorGeometry]:
        import win32api

        enable_dpi_awareness()
        monitors: list[MonitorGeometry] = []
        for idx, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors()):
            info = win32api.GetMonitorInfo(hmon)
            x, y, r, b = rect
            dpi_x = ctypes.c_uint(96)
            dpi_y = ctypes.c_uint(96)
            try:
                ctypes.windll.shcore.GetDpiForMonitor(int(hmon), 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
            except Exception:
                pass
            monitors.append(
                MonitorGeometry(
                    index=idx,
                    x=int(x),
                    y=int(y),
                    width=int(r - x),
                    height=int(b - y),
                    dpi=int(dpi_x.value or 96),
                    is_primary=bool(info.get("Flags", 0) & 1),
                    name=str(info.get("Device") or "").rstrip("\x00"),
                )
            )
        return monitors

    def is_window_elevated(self, hwnd: int) -> bool:
        """Fail-closed UIPI/elevation check using OpenProcessToken(TokenElevation=20)."""
        if os.name != "nt" or not hwnd:
            return False
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        pid = wintypes.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TOKEN_QUERY = 0x0008
        TokenElevation = 20
        ERROR_ACCESS_DENIED = 5
        ctypes.set_last_error(0)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        proc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not proc:
            return ctypes.get_last_error() == ERROR_ACCESS_DENIED
        tok = wintypes.HANDLE()
        try:
            adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
            adv.OpenProcessToken.restype = wintypes.BOOL
            if not adv.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(tok)):
                return ctypes.get_last_error() == ERROR_ACCESS_DENIED
            elev = wintypes.DWORD(0)
            ret_len = wintypes.DWORD(0)
            adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
            adv.GetTokenInformation.restype = wintypes.BOOL
            if not adv.GetTokenInformation(tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret_len)):
                return False
            return bool(elev.value)
        except Exception:
            return False
        finally:
            if tok:
                k32.CloseHandle(tok)
            k32.CloseHandle(proc)

    def get_focused_element_info(self) -> dict[str, Any] | None:
        """Read focused UIA element metadata without screenshots (redacts password values)."""
        try:
            from pywinauto.uia_defines import IUIA

            iuia = IUIA()
            focused = iuia.iuia.GetFocusedElement()
            if focused is None:
                return None
            is_pw = False
            try:
                is_pw = bool(focused.GetCurrentPropertyValue(30019))  # UIA_IsPasswordPropertyId
            except Exception:
                pass
            name = ""
            role = ""
            aid = ""
            rid = ""
            bounds = None
            try:
                name = str(focused.GetCurrentPropertyValue(30005) or "")[:80]  # Name
            except Exception:
                pass
            try:
                role = str(focused.GetCurrentPropertyValue(30004) or "")[:40]  # LocalizedControlType
            except Exception:
                pass
            try:
                aid = str(focused.GetCurrentPropertyValue(30011) or "")[:60]  # AutomationId
            except Exception:
                pass
            try:
                raw_rid = focused.GetRuntimeId()
                if raw_rid:
                    rid = ".".join(str(v) for v in raw_rid)
            except Exception:
                pass
            try:
                br = focused.CurrentBoundingRectangle
                if br:
                    bounds = (int(br.left), int(br.top), int(br.right - br.left), int(br.bottom - br.top))
            except Exception:
                pass
            out: dict[str, Any] = {
                "name": name,
                "role": role,
                "automation_id": aid,
                "runtime_id": rid,
                "control_type": int(focused.CurrentControlType),
                "bounds_px": bounds,
                "is_password": is_pw,
            }
            if not is_pw:
                try:
                    # UIA_ValueValuePropertyId = 30045; store hash & length only (never dump sensitive field text).
                    val = focused.GetCurrentPropertyValue(30045)
                    if isinstance(val, str):
                        val = val.replace("\r\n", "\n").replace("\r", "\n")
                        out["value_len"] = len(val)
                        out["value_hash"] = hashlib.sha256(val.encode("utf-8", errors="ignore")).hexdigest()[:16]
                except Exception:
                    pass
            return out
        except Exception:
            return None

    def get_scroll_state(self, hwnd: int) -> dict[str, Any] | None:
        """Read UIA ScrollPattern state from focused element or window without screenshots."""
        if not hwnd:
            return None
        try:
            from pywinauto.uia_defines import IUIA

            iuia = IUIA()
            candidates = []
            try:
                foc = iuia.iuia.GetFocusedElement()
                if foc is not None:
                    candidates.append(foc)
            except Exception:
                pass
            try:
                root = iuia.iuia.ElementFromHandle(int(hwnd))
                if root is not None:
                    candidates.append(root)
            except Exception:
                return None

            UIA_ScrollPatternId = 10004
            for el in candidates:
                cur = el
                for _depth in range(6):
                    if cur is None:
                        break
                    try:
                        # UIA_IsScrollPatternAvailablePropertyId = 30037
                        avail = bool(cur.GetCurrentPropertyValue(30037))
                        if avail:
                            pat = cur.GetCurrentPattern(UIA_ScrollPatternId)
                            if pat is not None:
                                sp = pat.QueryInterface(iuia.UIA_dll.IUIAutomationScrollPattern)
                                v_scroll = bool(getattr(sp, "CurrentVerticallyScrollable", False))
                                h_scroll = bool(getattr(sp, "CurrentHorizontallyScrollable", False))
                                if v_scroll or h_scroll:
                                    vp = float(sp.CurrentVerticalScrollPercent)
                                    hp = float(sp.CurrentHorizontalScrollPercent)
                                    vv = float(sp.CurrentVerticalViewSize)
                                    hv = float(sp.CurrentHorizontalViewSize)
                                    return {
                                        "source": "uia_scroll_pattern",
                                        "vertically_scrollable": v_scroll,
                                        "horizontally_scrollable": h_scroll,
                                        "vertical_percent": None if vp < 0 else round(vp, 2),
                                        "vertical_view_size": round(vv, 2),
                                        "horizontal_percent": None if hp < 0 else round(hp, 2),
                                        "horizontal_view_size": round(hv, 2),
                                    }
                    except Exception:
                        pass
                    try:
                        walker = iuia.iuia.ControlViewWalker
                        cur = walker.GetParentElement(cur)
                    except Exception:
                        break
            return None
        except Exception:
            return None

    def get_async_key_states(self, vks: tuple[int, ...]) -> dict[int, bool]:
        if os.name != "nt":
            return {}
        out: dict[int, bool] = {}
        try:
            for vk in vks:
                out[int(vk)] = bool(user32.GetAsyncKeyState(int(vk)) & 0x8000)
        except Exception:
            return {}
        return out


# Default-safe wrappers so minimal test fakes continue working without implementing every optional probe.
def get_monitors_safe(ad: AdapterBundle) -> list[MonitorGeometry]:
    fn = getattr(ad.win32, "get_monitors", None)
    if callable(fn):
        try:
            mons = fn()
            if mons:
                return list(mons)
        except Exception:
            pass
    try:
        vx, vy, vw, vh = ad.win32.get_virtual_desktop()
        return [MonitorGeometry(index=0, x=vx, y=vy, width=vw, height=vh, dpi=96, is_primary=True)]
    except Exception:
        return []


def is_window_elevated_safe(ad: AdapterBundle, hwnd: int) -> bool:
    fn = getattr(ad.win32, "is_window_elevated", None)
    if callable(fn):
        try:
            return bool(fn(hwnd))
        except Exception:
            return False
    return False


def get_focused_element_safe(ad: AdapterBundle) -> dict[str, Any] | None:
    fn = getattr(ad.win32, "get_focused_element_info", None)
    if callable(fn):
        try:
            return fn()
        except Exception:
            return None
    return None


def get_scroll_state_safe(ad: AdapterBundle, hwnd: int) -> dict[str, Any] | None:
    fn = getattr(ad.win32, "get_scroll_state", None)
    if callable(fn):
        try:
            return fn(hwnd)
        except Exception:
            return None
    return None


def get_async_keys_safe(ad: AdapterBundle, vks: tuple[int, ...]) -> dict[int, bool]:
    fn = getattr(ad.win32, "get_async_key_states", None)
    if callable(fn):
        try:
            return dict(fn(vks))
        except Exception:
            return {}
    return {}


class CaptureAdapter(Protocol):
    def grab_rgb(self, x: int, y: int, w: int, h: int) -> Any: ...  # returns PIL.Image.Image


class MssCaptureAdapter:
    def grab_rgb(self, x: int, y: int, w: int, h: int) -> Any:
        import mss
        from PIL import Image

        enable_dpi_awareness()
        with mss.MSS() as sct:
            raw = sct.grab({"left": int(x), "top": int(y), "width": int(w), "height": int(h)})
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


class InputAdapter(Protocol):
    def send_mouse_raw(self, flags: int, x: int | None = None, y: int | None = None, data: int = 0) -> int: ...
    def send_vk(self, vk: int, keyup: bool = False) -> int: ...
    def send_unicode_char(self, ch: str) -> int: ...


class LauncherAdapter(Protocol):
    def popen(self, argv: list[str], timeout_s: float = 5.0) -> int: ...


class SubprocessLauncherAdapter:
    def popen(self, argv: list[str], timeout_s: float = 5.0) -> int:
        proc = subprocess.Popen(argv, shell=False, close_fds=True)
        return int(proc.pid)


@dataclass
class AdapterBundle:
    clock: ClockAdapter
    win32: Win32Adapter
    capture: CaptureAdapter
    launcher: LauncherAdapter
    input_backend: InputAdapter | None = None


def default_adapters() -> AdapterBundle:
    return AdapterBundle(
        clock=SystemClock(),
        win32=RealWin32Adapter(),
        capture=MssCaptureAdapter(),
        launcher=SubprocessLauncherAdapter(),
        input_backend=None,  # input_control binds its own real SendInput when None
    )
