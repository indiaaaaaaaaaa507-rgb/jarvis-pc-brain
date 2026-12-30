"""Deterministic FFprobe/FFmpeg media inspection, EDL validation, NVENC smoke/fallback & synthetic vertical reel (R11, R12)."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from .config import FFMPEG_EXE, FFPROBE_EXE, get_allowed_user_roots, get_disk_free_bytes, resolve_safe_path
from .models import ErrorCode

_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MIN_FREE_BYTES = 100 * 1024 * 1024


def probe_encoders() -> dict[str, Any]:
    """Enumerate available H.264/HEVC encoders reported by FFmpeg (listing != proven working!)."""
    if not FFMPEG_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value, "encoders": []}
    proc = subprocess.run([FFMPEG_EXE, "-hide_banner", "-encoders"], shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=6.0, creationflags=_NO_WIN)
    found = [k for k in ("libx264", "h264_nvenc", "hevc_nvenc", "h264_qsv", "h264_mf") if k in proc.stdout]
    return {"ok": True, "code": ErrorCode.OK.value, "encoders": found}


def probe_media(path: str, allowed_roots: list[Path] | None = None) -> dict[str, Any]:
    if not FFPROBE_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value, "detail": "ffprobe_missing"}
    ok_p, resolved, reason = resolve_safe_path(path, allowed_roots=allowed_roots if allowed_roots is not None else get_allowed_user_roots(), must_exist=True)
    if not ok_p or resolved is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value if ("denied" in reason or "outside" in reason) else ErrorCode.NOT_FOUND.value, "detail": reason}
    argv = [FFPROBE_EXE, "-v", "error", "-show_format", "-show_streams", "-count_frames", "-of", "json", str(resolved)]
    try:
        proc = subprocess.run(argv, shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15.0, creationflags=_NO_WIN)
        if proc.returncode != 0:
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": (proc.stderr or "")[:180]}
        data = json.loads(proc.stdout)
        v_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "video"]
        a_streams = [s for s in data.get("streams", []) if s.get("codec_type") == "audio"]
        fmt = data.get("format", {})
        dur = float(fmt.get("duration") or 0.0)
        w = int(v_streams[0].get("width", 0)) if v_streams else 0
        h = int(v_streams[0].get("height", 0)) if v_streams else 0
        fps_raw = v_streams[0].get("r_frame_rate", "0/1") if v_streams else "0/1"
        try:
            num, den = fps_raw.split("/")
            fps = round(float(num) / max(float(den), 1.0), 3)
        except Exception:
            fps = 0.0
        frames = int(v_streams[0].get("nb_read_frames") or 0) if v_streams else 0
        return {
            "ok": True,
            "code": ErrorCode.OK.value,
            "duration_s": round(dur, 3),
            "width": w,
            "height": h,
            "orientation": "vertical" if h > w else ("horizontal" if w > h else "square"),
            "fps": fps,
            "frames": frames,
            "video_streams": len(v_streams),
            "audio_streams": len(a_streams),
            "size_bytes": resolved.stat().st_size,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": ErrorCode.TIMEOUT.value}
    except Exception as exc:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": str(exc)[:160]}


def encode_smoke_test(encoder: str = "h264_nvenc", duration_s: float = 2.0, size: str = "1080x1920", fps: int = 30, bitrate: str = "4M") -> dict[str, Any]:
    """Run an isolated synthetic encode + full decode verification (zero private media)."""
    if not FFMPEG_EXE or not FFPROBE_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value}
    if encoder not in ("h264_nvenc", "libx264"):
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "unsupported_encoder"}
    with tempfile.TemporaryDirectory(prefix="pcbrain_enc_") as td:
        out = Path(td) / f"smoke_{encoder}.mp4"
        argv = [
            FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={duration_s}",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_s}",
            "-c:v", encoder, "-b:v", bitrate, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(out),
        ]
        t0 = time.perf_counter()
        try:
            enc = subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=30.0, creationflags=_NO_WIN)
            enc_ms = (time.perf_counter() - t0) * 1000
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": ErrorCode.TIMEOUT.value, "encoder": encoder}
        if enc.returncode != 0 or not out.exists():
            return {"ok": False, "encoder": encoder, "code": "ENCODE_FAILED", "detail": (enc.stderr or "")[:200]}
        # Verify real decode with zero errors
        t1 = time.perf_counter()
        dec = subprocess.run([FFMPEG_EXE, "-v", "error", "-i", str(out), "-f", "null", "-"], shell=False, capture_output=True, text=True, timeout=15.0, creationflags=_NO_WIN)
        dec_ms = (time.perf_counter() - t1) * 1000
        info = probe_media(str(out), allowed_roots=[Path(td)])
        return {
            "ok": dec.returncode == 0 and bool(info.get("ok")) and not dec.stderr.strip(),
            "encoder": encoder,
            "size": size,
            "fps": fps,
            "bitrate": bitrate,
            "duration_s": duration_s,
            "encode_ms": round(enc_ms, 2),
            "decode_ms": round(dec_ms, 2),
            "frames": info.get("frames", 0),
            "bytes": info.get("size_bytes", 0),
            "decode_errors": dec.stderr.strip()[:120],
        }


def encode_with_fallback(duration_s: float = 2.0, prefer_nvenc: bool = True, size: str = "1080x1920", fps: int = 30) -> dict[str, Any]:
    """Try h264_nvenc if preferred; fall back cleanly to libx264 if NVENC fails."""
    if prefer_nvenc:
        nv = encode_smoke_test("h264_nvenc", duration_s=duration_s, size=size, fps=fps)
        if nv.get("ok"):
            return {**nv, "fallback_used": False}
        cpu = encode_smoke_test("libx264", duration_s=duration_s, size=size, fps=fps)
        return {**cpu, "fallback_used": True, "nvenc_error": nv.get("detail") or nv.get("code")}
    return {**encode_smoke_test("libx264", duration_s=duration_s, size=size, fps=fps), "fallback_used": False}


def validate_edl(edl: list[dict[str, Any]], allowed_roots: list[Path] | None = None) -> dict[str, Any]:
    if not isinstance(edl, list) or not edl:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "errors": ["edl_empty"]}
    errors: list[str] = []
    tracks_intervals: dict[str, list[tuple[float, float, int]]] = {}
    total_dur = 0.0
    roots = allowed_roots if allowed_roots is not None else get_allowed_user_roots()
    for idx, clip in enumerate(edl):
        src = str(clip.get("clip", "")).strip()
        track = str(clip.get("track", "V1"))
        allow_overlap = bool(clip.get("intentional_overlap", False))
        try:
            src_in = float(clip.get("source_in", 0.0))
            src_out = float(clip.get("source_out", 0.0))
            tl_pos = float(clip.get("timeline_position", 0.0))
        except (TypeError, ValueError):
            errors.append(f"clip[{idx}]:non_numeric_time")
            continue
        if src_in < 0 or src_out <= src_in:
            errors.append(f"clip[{idx}]:invalid_source_range")
            continue
        if tl_pos < 0:
            errors.append(f"clip[{idx}]:negative_timeline_position")
            continue
        dur = src_out - src_in
        total_dur = max(total_dur, tl_pos + dur)
        if src:
            ok_p, resolved, reason = resolve_safe_path(src, allowed_roots=roots, must_exist=True)
            if not ok_p or resolved is None:
                errors.append(f"clip[{idx}]:missing_or_denied_asset({reason})")
            else:
                info = probe_media(str(resolved), allowed_roots=roots)
                if info.get("ok") and info["duration_s"] > 0 and src_out > info["duration_s"] + 0.05:
                    errors.append(f"clip[{idx}]:source_out_exceeds_duration")
        if not allow_overlap:
            existing = tracks_intervals.setdefault(track, [])
            tl_end = tl_pos + dur
            for prev_s, prev_e, prev_i in existing:
                if tl_pos < prev_e - 1e-3 and tl_end > prev_s + 1e-3:
                    errors.append(f"clip[{idx}]:overlaps_clip[{prev_i}]_on_{track}")
            existing.append((tl_pos, tl_end, idx))
    return {"ok": len(errors) == 0, "code": ErrorCode.OK.value if not errors else ErrorCode.INVALID_INPUT.value, "clip_count": len(edl), "expected_duration_s": round(total_dur, 3), "errors": errors}


def render_synthetic_vertical_reel(output_path: str, duration_s: float = 30.0, size: str = "360x640", encoder: str = "libx264", allowed_roots: list[Path] | None = None) -> dict[str, Any]:
    if not FFMPEG_EXE or not FFPROBE_EXE:
        return {"ok": False, "code": ErrorCode.NOT_FOUND.value}
    roots = allowed_roots if allowed_roots is not None else get_allowed_user_roots()
    ok_p, out, reason = resolve_safe_path(output_path, allowed_roots=roots, must_exist=False)
    if not ok_p or out is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": reason}
    if out.exists():
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "output_already_exists_refusing_overwrite"}
    if get_disk_free_bytes(out.parent) < _MIN_FREE_BYTES:
        return {"ok": False, "code": ErrorCode.LOW_DISK.value}
    out.parent.mkdir(parents=True, exist_ok=True)
    seg = round(float(duration_s) / 2.0 + 0.5, 2)
    with tempfile.TemporaryDirectory(prefix="pcbrain_reel_") as td:
        c1 = Path(td) / "clip1.mp4"
        c2 = Path(td) / "clip2.mp4"
        subprocess.run([FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=#1e3a5f:s={size}:r=24:d={seg}", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seg}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(c1)], shell=False, check=True, timeout=30.0, creationflags=_NO_WIN)
        subprocess.run([FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=#7c3aed:s={size}:r=24:d={seg}", "-f", "lavfi", "-i", f"sine=frequency=554:duration={seg}", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(c2)], shell=False, check=True, timeout=30.0, creationflags=_NO_WIN)
        offset = round(seg - 1.0, 2)
        fc = f"[0:v][1:v]xfade=transition=fade:duration=1:offset={offset},drawbox=x=20:y=30:w=220:h=44:color=white@0.25:t=fill[v];[0:a][1:a]acrossfade=d=1[a]"
        enc_args = ["-c:v", "h264_nvenc", "-b:v", "3M"] if encoder == "h264_nvenc" else ["-c:v", "libx264", "-preset", "ultrafast"]
        subprocess.run([FFMPEG_EXE, "-y", "-hide_banner", "-loglevel", "error", "-i", str(c1), "-i", str(c2), "-filter_complex", fc, "-map", "[v]", "-map", "[a]", *enc_args, "-pix_fmt", "yuv420p", "-c:a", "aac", str(out)], shell=False, check=True, timeout=45.0, creationflags=_NO_WIN)
    dec = subprocess.run([FFMPEG_EXE, "-v", "error", "-i", str(out), "-f", "null", "-"], shell=False, capture_output=True, text=True, timeout=15.0, creationflags=_NO_WIN)
    probe = probe_media(str(out), allowed_roots=roots)
    return {
        "ok": dec.returncode == 0 and bool(probe.get("ok")) and abs(probe.get("duration_s", 0.0) - duration_s) <= 0.6 and probe.get("orientation") == "vertical" and probe.get("audio_streams", 0) >= 1,
        "output": str(out),
        "probe": probe,
    }
