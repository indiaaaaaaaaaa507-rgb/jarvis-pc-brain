"""Guarded Microsoft Office inspection (COM) and race-safe, non-overwriting PowerPoint creation (R05)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .config import get_allowed_user_roots, get_disk_free_bytes, is_protected_window_title, resolve_safe_path
from .gate import GateService, get_gate
from .models import ErrorCode

_MIN_FREE_BYTES = 50 * 1024 * 1024


def office_inspect_active(app: str = "auto", gate: GateService | None = None) -> dict[str, Any]:
    g = gate or get_gate()
    paused, pause_reason, _ = g.get_effective_pause()
    if paused:
        return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": pause_reason, "requires_user": True}

    import pythoncom
    import win32com.client

    target = (app or "auto").strip().lower()
    targets = ["powerpoint", "excel", "word"] if target == "auto" else [target]
    result: dict[str, Any] = {}
    pythoncom.CoInitialize()
    try:
        for name in targets:
            if name == "powerpoint":
                try:
                    ppt = win32com.client.GetActiveObject("PowerPoint.Application")
                    if ppt.Presentations.Count == 0:
                        result["powerpoint"] = {"running": True, "open_presentations": 0}
                        continue
                    pres = ppt.ActivePresentation
                    if is_protected_window_title(pres.Name):
                        result["powerpoint"] = {"running": True, "protected": True}
                        continue
                    active_slide_idx = None
                    try:
                        active_slide_idx = int(ppt.ActiveWindow.View.Slide.SlideIndex)
                    except Exception:
                        pass
                    result["powerpoint"] = {"running": True, "name": pres.Name[:80], "slide_count": int(pres.Slides.Count), "active_slide": active_slide_idx}
                except Exception:
                    result["powerpoint"] = {"running": False}
            elif name == "excel":
                try:
                    xl = win32com.client.GetActiveObject("Excel.Application")
                    if xl.Workbooks.Count == 0:
                        result["excel"] = {"running": True, "open_workbooks": 0}
                        continue
                    wb = xl.ActiveWorkbook
                    ws = xl.ActiveSheet
                    if is_protected_window_title(wb.Name):
                        result["excel"] = {"running": True, "protected": True}
                        continue
                    sheets = [wb.Sheets(i).Name[:40] for i in range(1, min(wb.Sheets.Count + 1, 21))]
                    result["excel"] = {"running": True, "name": wb.Name[:80], "active_sheet": ws.Name[:40], "sheets": sheets, "used_range": f"{ws.UsedRange.Rows.Count}x{ws.UsedRange.Columns.Count}"}
                except Exception:
                    result["excel"] = {"running": False}
            elif name == "word":
                try:
                    wd = win32com.client.GetActiveObject("Word.Application")
                    if wd.Documents.Count == 0:
                        result["word"] = {"running": True, "open_documents": 0}
                        continue
                    doc = wd.ActiveDocument
                    if is_protected_window_title(doc.Name):
                        result["word"] = {"running": True, "protected": True}
                        continue
                    result["word"] = {"running": True, "name": doc.Name[:80], "characters": int(doc.Characters.Count) if doc.Characters else 0}
                except Exception:
                    result["word"] = {"running": False}
            else:
                result[name] = {"code": ErrorCode.INVALID_INPUT.value}
    finally:
        pythoncom.CoUninitialize()
    return {"ok": True, "code": ErrorCode.OK.value, "apps": result}


def pptx_create_deck(
    output_path: str,
    slides: list[dict[str, Any]],
    open_after: bool = False,
    allow_overwrite: bool = False,
    dry_run: bool = False,
    request_id: str | None = None,
    allowed_roots: list[Path] | None = None,
    gate: GateService | None = None,
) -> dict[str, Any]:
    g = gate or get_gate()
    payload = {"op": "pptx_create", "path": output_path, "n": len(slides or [])}
    if not dry_run and request_id:
        st, _ = g.check_idempotency(request_id, payload=payload)
        if st == "mismatch":
            return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "request_id_payload_mismatch"}
        if st == "duplicate":
            return {"ok": False, "code": ErrorCode.UNKNOWN_OUTCOME.value, "duplicate_blocked": True}

    dec = g.authorize("pptx_create", dry_run=dry_run)
    if not dec.allowed:
        return {"ok": False, "blocked": True, "code": dec.code.value, "reason": dec.reason, "requires_user": dec.requires_user}

    raw = (output_path or "").strip()
    if not raw.lower().endswith(".pptx"):
        raw = raw + ".pptx"
    ok_p, out, reason = resolve_safe_path(raw, allowed_roots=allowed_roots if allowed_roots is not None else get_allowed_user_roots(), must_exist=False)
    if not ok_p or out is None:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": reason}
    if out.exists() and not allow_overwrite:
        return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "refusing_to_overwrite_existing_file", "requires_user": True}
    if not slides:
        return {"ok": False, "code": ErrorCode.INVALID_INPUT.value, "detail": "slides_empty"}
    if get_disk_free_bytes(out.parent) < _MIN_FREE_BYTES:
        return {"ok": False, "code": ErrorCode.LOW_DISK.value, "detail": "insufficient_disk_space"}
    if dry_run:
        return {"ok": True, "status": "dry_run", "code": ErrorCode.DRY_RUN.value, "path": str(out), "slide_count": len(slides)}

    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    out.parent.mkdir(parents=True, exist_ok=True)
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    for idx, spec in enumerate(slides):
        title_text = str(spec.get("title", f"Slide {idx + 1}"))
        subtitle_text = str(spec.get("subtitle", "") or "")
        bullets = [str(b) for b in (spec.get("bullets") or []) if str(b).strip()]
        notes_text = str(spec.get("notes", "") or "")
        if idx == 0 and not bullets:
            slide = prs.slides.add_slide(prs.slide_layouts[0])
            slide.shapes.title.text = title_text
            if subtitle_text and len(slide.placeholders) > 1:
                slide.placeholders[1].text = subtitle_text
        else:
            slide = prs.slides.add_slide(prs.slide_layouts[1] if bullets else prs.slide_layouts[5])
            slide.shapes.title.text = title_text
            if slide.shapes.title.text_frame.paragraphs:
                for run in slide.shapes.title.text_frame.paragraphs[0].runs:
                    run.font.size = Pt(32)
                    run.font.bold = True
                    run.font.color.rgb = RGBColor(24, 34, 56)
            if bullets and len(slide.placeholders) > 1:
                tf = slide.placeholders[1].text_frame
                tf.clear()
                for b_i, line in enumerate(bullets):
                    p = tf.paragraphs[0] if b_i == 0 else tf.add_paragraph()
                    p.text = line
                    p.level = 0
                    p.space_after = Pt(10)
                    for run in p.runs:
                        run.font.size = Pt(20)
            elif subtitle_text:
                tb = slide.shapes.add_textbox(Inches(0.9), Inches(2.0), Inches(11.5), Inches(4.5))
                p = tb.text_frame.paragraphs[0]
                p.text = subtitle_text
                for run in p.runs:
                    run.font.size = Pt(22)
        if notes_text:
            slide.notes_slide.notes_text_frame.text = notes_text

    # R05: Re-check pause & race-safe non-overwrite right before publish/rename!
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    prs.save(str(tmp))
    try:
        paused, preason, _ = g.get_effective_pause()
        if paused:
            return {"ok": False, "blocked": True, "code": ErrorCode.PAUSED.value, "reason": preason}
        if out.exists() and not allow_overwrite:
            return {"ok": False, "code": ErrorCode.PERMISSION_REQUIRED.value, "detail": "target_created_during_save_race"}
        os.replace(str(tmp), str(out))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass

    opened = False
    if open_after:
        paused, preason, _ = g.get_effective_pause()
        if paused:
            return {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "path": str(out), "slide_count": len(slides), "opened": False, "open_blocked": preason}
        os.startfile(str(out))
        opened = True
    res = {"ok": True, "status": "ok", "code": ErrorCode.OK.value, "path": str(out), "slide_count": len(slides), "opened": opened}
    g.record_idempotency(request_id, res, payload=payload)
    return res
