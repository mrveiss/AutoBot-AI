# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Duplicate code by content hashing (split from ``development_speedup_agent.py``, #24409).

Each file is read, hashed and parsed in a worker thread, one file at a time. Overlapping windows of one
duplicate are joined into one finding, and both the findings and their places are bounded.
"""

import ast
import asyncio
import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

from agents.npu_code_search_scan import CodeIndexError, FileCounts, too_large
from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: How many findings of each kind, and places per finding, an answer carries.
MAX_FINDINGS = 100
MAX_PLACES = 20
_PREVIEW_CHARS = 200
_MIN_BLOCK_CHARS = 50

Place = Tuple[str, int]  # (file path, first line)


@dataclass
class _Finding:
    preview: str
    places: List[Place]
    size_lines: int
    signature: str

    @property
    def saved_lines(self) -> int:
        return self.size_lines * (len(self.places) - 1)

    def to_dict(self) -> Dict[str, Any]:
        long = len(self.preview) > _PREVIEW_CHARS
        return {
            "content_preview": self.preview[:_PREVIEW_CHARS] + "..." if long else self.preview,
            "locations": self.places[:MAX_PLACES],
            "total_places": len(self.places),
            "capped": len(self.places) > MAX_PLACES,
            "similarity_score": 1.0,  # exact match after normalizing
            "size_lines": self.size_lines,
            "hash_signature": self.signature,
        }


def _normalize(code: str) -> str:
    """Code without comments and with whitespace collapsed."""
    return re.sub(r"\s+", " ", re.sub(r"#.*$", "", code, flags=re.MULTILINE)).strip()


def _merge_windows(blocks: Dict[str, List[Place]], previews: Dict[str, str], size: int) -> List[_Finding]:
    """One finding per run of overlapping windows found in the same places."""
    by_shape: Dict[tuple, list] = defaultdict(list)
    for digest, places in blocks.items():
        if len(places) > 1:
            path, line = places[0]
            shape = tuple((other, number - line) for other, number in places)
            by_shape[(path, shape)].append((line, digest, places))

    findings = []
    for windows in by_shape.values():
        windows.sort()
        start, digest, places = windows[0]
        last = start
        for line, next_digest, next_places in windows[1:]:
            if line > last + size:
                findings.append(_Finding(previews[digest], places, last + size - start, digest))
                start, digest, places = line, next_digest, next_places
            last = line
        findings.append(_Finding(previews[digest], places, last + size - start, digest))
    return findings


class _Collector:
    """Hashes of blocks and functions over the files given to it."""

    def __init__(self, block_lines: int):
        self.block_lines = block_lines
        self.blocks: Dict[str, List[Place]] = defaultdict(list)
        self.previews: Dict[str, str] = {}
        self.functions: Dict[str, List[Place]] = defaultdict(list)
        self.sources: Dict[str, str] = {}

    def add_file(self, path: str) -> None:
        with open(path, "r", encoding="utf-8", errors="ignore") as handle:
            content = handle.read()
        self._add_blocks(content, path)
        self._add_functions(content, path)

    def _add_blocks(self, content: str, path: str) -> None:
        lines, size = content.splitlines(), self.block_lines
        for i in range(len(lines) - size + 1):
            block = "\n".join(lines[i : i + size])
            normalized = _normalize(block)
            if len(normalized) <= _MIN_BLOCK_CHARS:  # trivial
                continue
            digest = hashlib.sha256(normalized.encode()).hexdigest()
            places = self.blocks[digest]
            if places and places[-1][0] == path and i + 1 < places[-1][1] + size:
                continue  # overlaps the place just recorded in this file
            places.append((path, i + 1))
            self.previews.setdefault(digest, block[: _PREVIEW_CHARS + 1])

    def _add_functions(self, content: str, path: str) -> None:
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            logger.debug("Skipping functions of a file with a syntax error: %s", exc)
            return
        lines = content.split("\n")
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            source = "\n".join(lines[node.lineno - 1 : node.end_lineno])
            digest = hashlib.sha256(_normalize(source).encode()).hexdigest()
            self.functions[digest].append((path, node.lineno))
            self.sources.setdefault(digest, source.strip())

    def report(self, files: FileCounts) -> Dict[str, Any]:
        blocks = _merge_windows(self.blocks, self.previews, self.block_lines)
        functions = [
            _Finding(self.sources[digest], places, len(self.sources[digest].splitlines()), f"func_{digest}")
            for digest, places in self.functions.items()
            if len(places) > 1
        ]
        found = blocks + functions
        for findings in (blocks, functions):
            findings.sort(key=lambda f: f.saved_lines, reverse=True)
        return {
            "total_duplicates": len(found),
            "code_block_duplicates": [f.to_dict() for f in blocks[:MAX_FINDINGS]],
            "function_duplicates": [f.to_dict() for f in functions[:MAX_FINDINGS]],
            "potential_savings": {
                "lines_of_code": sum(f.saved_lines for f in found),
                "estimated_files_affected": len({path for f in found for path, _ in f.places}),
            },
            "capped": max(len(blocks), len(functions)) > MAX_FINDINGS or any(len(f.places) > MAX_PLACES for f in found),
            "files": files.to_dict(),
        }


async def scan_duplicates(paths: List[str], block_lines: int) -> Dict[str, Any]:
    """Duplicate blocks and functions over ``paths``; fails if there are files and none could be read."""
    collector, files = _Collector(block_lines), FileCounts(seen=len(paths))
    for path in paths:
        if too_large(path):
            files.left_out_large += 1
            continue
        try:
            await asyncio.to_thread(collector.add_file, path)
            files.read += 1
        except Exception as exc:
            logger.error("Error analyzing %s: %s", path, exc)
            files.not_read += 1
    if files.not_read and not files.read:
        raise CodeIndexError("No file could be read")
    return await asyncio.to_thread(collector.report, files)
