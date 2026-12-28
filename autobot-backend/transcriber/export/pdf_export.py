# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# autobot-backend/transcriber/export/pdf_export.py
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Export transcript to PDF via HTML→WeasyPrint."""

import html as html_lib

from autobot_shared.logging_manager import get_logger
from transcriber.util import format_timestamp as _fmt_ts

logger = get_logger(__name__)

_SPEAKER_COLORS = ["#1a73e8", "#d93425", "#188a38", "#fbbc04", "#8a2be2"]


_STYLE = """
  body {font-family: sans-serif; font-size: 11pt; margin: 2cm;}
  h1 {font-size: 16pt;}
  .speaker {font-weight: bold;}
  .summary {white-space: pre-wrap; margin-bottom: 1.5em;}
  .ts {font-style: italic; color: #666; font-size: 9pt;}
  .notes {color: #555; font-size: 9pt; margin: 2px 0 6px 1em;}
"""


def _segment_html(seg: dict, color: str, *, timestamps: bool, notes: bool, names: bool) -> str:
    ts = spk = notes_html = ""
    if timestamps:
        ts = f'<span class="ts">[{_fmt_ts(seg["start_time"])} → {_fmt_ts(seg["end_time"])}]</span> '
    if names:
        speaker = html_lib.escape(seg.get("speaker_name", "Unknown"))
        spk = f'<span class="speaker" style="color:{color}">{speaker}</span> '
    if notes and seg.get("notes"):
        items = "".join(f'<li>{html_lib.escape(n["content"])}</li>' for n in seg["notes"])
        notes_html = f'<ul class="notes">{items}</ul>'
    return f'<p>{spk}{ts}{html_lib.escape(seg["text"])}{notes_html}</p>'


def build_pdf(
    title: str,
    segments: list[dict],
    *,
    include_timestamps: bool,
    include_notes: bool,
    include_speaker_names: bool,
    summary: str | None = None,
) -> bytes:
    from weasyprint import HTML

    speaker_index: dict[str, int] = {}
    rows = []
    for seg in segments:
        index = speaker_index.setdefault(seg.get("speaker_name", "Unknown"), len(speaker_index))
        color = _SPEAKER_COLORS[index % len(_SPEAKER_COLORS)]
        flags = {"timestamps": include_timestamps, "notes": include_notes, "names": include_speaker_names}
        rows.append(_segment_html(seg, color, **flags))
    summary_html = f'<div class="summary">{html_lib.escape(summary)}</div>' if summary else ""
    head = f'<head><meta charset="utf-8">\n<style>{_STYLE}</style></head>'
    body = f'<body><h1>{html_lib.escape(title)}</h1>\n{summary_html}\n{"".join(rows)}\n</body>'
    return HTML(string=f"<!DOCTYPE html>\n<html>{head}\n{body}</html>").write_pdf()
