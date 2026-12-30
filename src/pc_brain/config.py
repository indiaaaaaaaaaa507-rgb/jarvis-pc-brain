"""Shared paths, verified CLI binaries, allowlists, validators, and fail-closed latch helpers.

No import-time directory creation, DB seeding, or controller startup.
"""

from __future__ import annotations

import ctypes
import json
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

USER_HOME = Path.home()
GLOBAL_PROJECT_ID = "__global__"


def get_data_dir(create: bool = True) -> Path:
    d = Path(os.environ.get("PC_BRAIN_DATA_DIR") or (USER_HOME / ".jarvis-pc-brain"))
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def get_memory_db_path() -> Path:
    return get_data_dir() / "memory.db"


def get_som_cache_path() -> Path:
    return get_data_dir() / "som_cache.json"


def get_gate_state_path() -> Path:
    return get_data_dir() / "gate_state.json"


def get_consent_state_path() -> Path:
    return get_data_dir() / "consents.json"


def get_idempotency_path() -> Path:
    return get_data_dir() / "idempotency.json"


def get_baseline_frame_path() -> Path:
    return get_data_dir() / "baseline_frame.png"


def get_screenshot_dir() -> Path:
    return get_data_dir() / "debug_screenshots"


def get_mutex_name() -> str:
    return os.environ.get("PC_BRAIN_MUTEX_NAME") or "Local\\JarvisPcBrainWriterV2"


# Lazy compat aliases removed from import-time mkdir; kept as functions above.
DATA_DIR = Path(os.environ.get("PC_BRAIN_DATA_DIR") or (USER_HOME / ".jarvis-pc-brain"))

_WINGET_PKGS = USER_HOME / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"


def _find_tool(name: str, fallback_candidates: list[Path]) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for cand in fallback_candidates:
        if cand.exists():
            return str(cand)
    return None


RG_EXE = _find_tool(
    "rg",
    [
        _WINGET_PKGS
        / "BurntSushi.ripgrep.MSVC_Microsoft.Winget.Source_8wekyb3d8bbwe"
        / "ripgrep-16.0.0-x86_64-pc-windows-msvc"
        / "rg.exe",
        *list(_WINGET_PKGS.glob("BurntSushi.ripgrep*/**/rg.exe")),
    ],
)

FD_EXE = _find_tool(
    "fd",
    [
        _WINGET_PKGS
        / "sharkdp.fd_Microsoft.Winget.Source_8wekyb3d8bbwe"
        / "fd-v10.5.2-x86_64-pc-windows-msvc"
        / "fd.exe",
        *list(_WINGET_PKGS.glob("sharkdp.fd*/**/fd.exe")),
    ],
)

JQ_EXE = _find_tool(
    "jq",
    [
        _WINGET_PKGS / "jqlang.jq_Microsoft.Winget.Source_8wekyb3d8bbwe" / "jq.exe",
        *list(_WINGET_PKGS.glob("jqlang.jq*/**/jq.exe")),
    ],
)

ES_EXE = _find_tool(
    "es",
    [
        _WINGET_PKGS / "voidtools.Everything.Cli_Microsoft.Winget.Source_8wekyb3d8bbwe" / "es.exe",
        *list(_WINGET_PKGS.glob("voidtools.Everything.Cli*/**/es.exe")),
    ],
)

FFMPEG_EXE = _find_tool("ffmpeg", [*list(_WINGET_PKGS.glob("Gyan.FFmpeg*/**/ffmpeg.exe"))])
FFPROBE_EXE = _find_tool("ffprobe", [*list(_WINGET_PKGS.glob("Gyan.FFmpeg*/**/ffprobe.exe"))])

_RAW_APPS: dict[str, list[str]] = {
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "brave": [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"],
    "edge": [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
    "blender": [r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"],
    "powerpoint": [r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE"],
    "excel": [r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE"],
    "word": [r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE"],
    "vlc": [r"C:\Program Files\VideoLAN\VLC\vlc.exe"],
    "everything": [r"C:\Program Files\Everything\Everything.exe"],
    "telegram": [str(USER_HOME / "AppData" / "Roaming" / "Telegram Desktop" / "Telegram.exe")],
    "paint": [r"C:\Windows\System32\mspaint.exe", "mspaint.exe"],
    "notepad": [r"C:\Windows\System32\notepad.exe", "notepad.exe"],
    "calc": [r"C:\Windows\System32\calc.exe", "calc.exe"],
    "explorer": [r"C:\Windows\explorer.exe", "explorer.exe"],
    "vscode": [
        str(USER_HOME / "AppData" / "Local" / "Programs" / "Microsoft VS Code" / "Code.exe"),
        shutil.which("code") or "",
    ],
}

APP_REGISTRY: dict[str, str] = {}
for _alias, _paths in _RAW_APPS.items():
    for _p in _paths:
        if _p and (Path(_p).exists() or shutil.which(_p)):
            APP_REGISTRY[_alias] = _p
            break


def get_allowed_user_roots() -> list[Path]:
    return [
        USER_HOME / "Desktop",
        USER_HOME / "Documents",
        USER_HOME / "Downloads",
        USER_HOME / "Pictures",
        USER_HOME / "Videos",
        USER_HOME / ".gemini" / "antigravity" / "scratch",
        Path(tempfile.gettempdir()),
    ]


ALLOWED_USER_ROOTS: list[Path] = get_allowed_user_roots()

SENSITIVE_PATH_PATTERNS = re.compile(
    r"(^|[\\/])(\.env(\..+)?|\.ssh|\.aws|\.gnupg|id_rsa|id_ed25519|cookies|login data|web data|credentials.*\.json|.*\.pfx|.*\.pem|.*\.key)($|[\\/])",
    re.IGNORECASE,
)

PROTECTED_WINDOW_TITLE_RE = re.compile(
    r"(password|passcode|bitwarden|1password|keepass|credential|sign in|log ?in|otp|banking|upi|payment|checkout|wallet|windows security|user account control)",
    re.IGNORECASE,
)

ALLOWED_URL_SCHEMES = frozenset({"http", "https"})


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Atomic JSON persistence via same-dir temp file + flush + fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_skydive_state_path() -> Path:
    base = os.environ.get("SKYDIVE_DATA_DIR")
    if base:
        return Path(base) / "state.json"
    local = os.environ.get("LOCALAPPDATA") or str(USER_HOME / "AppData" / "Local")
    return Path(local) / "AntigravitySkydive" / "state.json"


def _pid_alive(pid: int) -> bool:
    try:
        import psutil

        return pid > 0 and psutil.pid_exists(pid)
    except Exception:
        return False


def is_skydive_paused(max_age_s: float = 8.0) -> tuple[bool, str]:
    """Fail-closed reader for the shared AntigravitySkydive safety latch.

    Missing, unreadable, corrupt, invalid schema, dead watcher_pid, or stale timestamp -> paused=True.
    """
    path = get_skydive_state_path()
    try:
        if not path.exists():
            return True, "pause_state_missing_fail_closed"
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("paused"), bool):
            return True, "pause_state_invalid_schema_fail_closed"
        if data["paused"]:
            return True, str(data.get("pause_reason") or "skydive_paused")
        wpid = data.get("watcher_pid")
        if type(wpid) is not int or not _pid_alive(wpid):
            return True, "watcher_dead_fail_closed"
        age = time.time() - float(data.get("updated_at", 0))
        if not math.isfinite(age) or not -1.0 <= age <= max_age_s:
            return True, "pause_state_stale_fail_closed"
        return False, ""
    except Exception:
        return True, "pause_state_unreadable_fail_closed"


def is_protected_window_title(title: str) -> bool:
    return bool(PROTECTED_WINDOW_TITLE_RE.search(title or ""))


def validate_safe_url(raw_url: str) -> tuple[bool, str, str]:
    u = (raw_url or "").strip()
    if not u:
        return False, "", "empty_url"
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in u):
        return False, "", "control_chars_in_url"
    if "://" not in u:
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", u):
            return False, "", "disallowed_url_scheme"
        u = "https://" + u
    parsed = urlparse(u)
    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES:
        return False, "", f"disallowed_scheme:{parsed.scheme}"
    if not parsed.netloc or parsed.username or parsed.password:
        return False, "", "invalid_or_credentialed_url"
    return True, u, "ok"


def is_reparse_point(path: Path) -> bool:
    try:
        st = os.lstat(str(path))
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x0400) or os.path.islink(str(path))
    except OSError:
        return False


def resolve_safe_path(
    raw_path: str,
    allowed_roots: list[Path] | None = None,
    allow_sensitive: bool = False,
    must_exist: bool = False,
    allow_reparse: bool = False,
) -> tuple[bool, Path | None, str]:
    text = (raw_path or "").strip()
    if not text:
        return False, None, "empty_path"
    if "\x00" in text:
        return False, None, "null_byte_in_path"
    if text.startswith(("\\\\", "//")):
        return False, None, "unc_path_denied"

    candidate = Path(text).expanduser()
    if not allow_reparse:
        try:
            if candidate.exists() or os.path.lexists(str(candidate)):
                if is_reparse_point(candidate):
                    return False, None, "reparse_point_denied"
            for parent in candidate.parents:
                if parent.exists() and is_reparse_point(parent):
                    return False, None, "reparse_ancestor_denied"
        except OSError:
            return False, None, "path_stat_error"

    try:
        resolved = candidate.resolve(strict=must_exist)
    except FileNotFoundError:
        return False, None, "path_not_found"
    except OSError:
        return False, None, "path_resolve_error"

    if str(resolved).startswith(("\\\\", "//")):
        return False, None, "resolved_unc_denied"

    if not allow_sensitive and SENSITIVE_PATH_PATTERNS.search(str(resolved)):
        return False, None, "sensitive_path_denied"

    roots = allowed_roots if allowed_roots is not None else get_allowed_user_roots()
    if roots:
        ok_root = False
        for r in roots:
            try:
                resolved.relative_to(r.resolve())
                ok_root = True
                break
            except (ValueError, OSError):
                continue
        if not ok_root:
            return False, None, "outside_allowed_roots"

    return True, resolved, "ok"


def get_disk_free_bytes(path: Path | None = None) -> int:
    target = path or get_data_dir(create=False)
    try:
        return int(shutil.disk_usage(str(target)).free)
    except OSError:
        return 0


def is_production_data_dir(path: Path) -> bool:
    try:
        return path.resolve() == (USER_HOME / ".jarvis-pc-brain").resolve()
    except OSError:
        return False


_DPI_INIT = False


def enable_dpi_awareness() -> None:
    global _DPI_INIT
    if _DPI_INIT or os.name != "nt":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass
    _DPI_INIT = True
