# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/export/docx_export.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Export transcript to Word (.docx) format using python-docx."""

import io

from docx import Document
from docx.shared import RGBColor

from transcriber.util import format_timestamp as _fmt_ts

_SPEAKER_COLORS = [
    RGBColor(0x1A, 0x73, 0xE8),
    RGBColor(0xD9, 0x34, 0x25),
    RGBColor(0x18, 0x8A, 0x38),
    RGBColor(0xFB, 0xBC, 0x04),
    RGBColor(0x8A, 0x2B, 0xE2),
]


def _add_segment(doc, seg: dict, color: RGBColor, *, timestamps: bool, notes: bool, names: bool) -> None:
    p = doc.add_paragraph()
    if names:
        run = p.add_run(f"{seg.get('speaker_name', 'Unknown')}")
        run.bold = True
        run.font.color.rgb = color
        p.add_run("  ")
    if timestamps:
        p.add_run(f"[{_fmt_ts(seg['start_time'])} → {_fmt_ts(seg['end_time'])}]  ").italic = True
    p.add_run(seg["text"])
    if notes and seg.get("notes"):
        for note in seg["notes"]:
            doc.add_paragraph(style="Quote").add_run(f"📝 {note['content']}")


def build_docx(
    title: str,
    segments: list[dict],
    *,
    include_timestamps: bool,
    include_notes: bool,
    include_speaker_names: bool,
    summary: str | None = None,
) -> bytes:
    doc = Document()
    doc.add_heading(title, level=1)
    for line in (summary or "").splitlines():
        doc.add_paragraph(line)
    speaker_index: dict[str, int] = {}
    for seg in segments:
        index = speaker_index.setdefault(seg.get("speaker_name", "Unknown"), len(speaker_index))
        color = _SPEAKER_COLORS[index % len(_SPEAKER_COLORS)]
        flags = {"timestamps": include_timestamps, "notes": include_notes, "names": include_speaker_names}
        _add_segment(doc, seg, color, **flags)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
