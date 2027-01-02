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
import bisect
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
    places: List[Place]
    size_lines: int
    signature: str
    preview: str = ""  # read only for a finding that is shown
    sizes: List[int] | None = None  # lines per place, where places differ (a function's comments)

    def size_at(self, number: int) -> int:
        return self.sizes[number] if self.sizes else self.size_lines

    @property
    def saved_lines(self) -> int:
        return sum(self.size_at(number) for number in range(1, len(self.places)))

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


def _union(ranges: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """Half-open line ranges with overlapping and touching ones joined."""
    joined: List[Tuple[int, int]] = []
    for start, end in sorted(ranges):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def _covered(places: List[Place], size: int) -> Dict[str, List[Tuple[int, int]]]:
    by_path: Dict[str, list] = defaultdict(list)
    for path, line in places:
        by_path[path].append((line, line + size))
    return {path: _union(ranges) for path, ranges in by_path.items()}


def _normalize(code: str) -> str:
    """Code without comments and with whitespace collapsed."""
    return re.sub(r"\s+", " ", re.sub(r"#.*$", "", code, flags=re.MULTILINE)).strip()


def _closest(places: List[Place]) -> float:
    """The smallest distance between two places in one file: a longer finding would overlap itself."""
    gaps = [later[1] - earlier[1] for earlier, later in zip(places, places[1:]) if earlier[0] == later[0]]
    return min(gaps, default=float("inf"))


def _merge_windows(blocks: Dict[bytes, List[Place]], size: int) -> List[_Finding]:
    """One finding per run of overlapping windows found in the same places."""
    by_shape: Dict[tuple, list] = defaultdict(list)
    for digest, places in blocks.items():
        if len(places) > 1:
            path, line = places[0]
            shape = tuple((other, number - line) for other, number in places)
            by_shape[(path, shape)].append((line, digest, places))

    findings = []

    def _add(start: int, last: int, digest: bytes, places: List[Place]) -> None:
        findings.append(_Finding(places, int(min(last + size - start, _closest(places))), digest.hex()))

    for windows in by_shape.values():
        windows.sort()
        start, digest, places = windows[0]
        last = start
        for line, next_digest, next_places in windows[1:]:
            if line > last + size:
                _add(start, last, digest, places)
                start, digest, places = line, next_digest, next_places
            last = line
        _add(start, last, digest, places)
    return findings


def _drop_contained(findings: List[_Finding]) -> List[_Finding]:
    """Without the findings whose every place already lies inside one other, larger finding.

    So a repetition inside such a finding is not reported on its own.
    """
    measured = [(finding, _covered(finding.places, finding.size_lines)) for finding in findings]
    measured.sort(key=lambda m: sum(end - start for ranges in m[1].values() for start, end in ranges), reverse=True)
    kept: List[Tuple[_Finding, Dict[str, list]]] = []
    starts: Dict[str, List[Tuple[int, int]]] = defaultdict(list)  # path -> (range start, index into kept)
    longest = 0
    for finding, cover in measured:
        path, line = finding.places[0]
        low = bisect.bisect_left(starts[path], (line - longest, 0))
        near = {index for _, index in starts[path][low : bisect.bisect_right(starts[path], (line, len(kept)))]}
        if any(_inside(finding, kept[index][1]) for index in near):
            continue
        for other, ranges in cover.items():
            for start, end in ranges:
                bisect.insort(starts[other], (start, len(kept)))
                longest = max(longest, end - start)
        kept.append((finding, cover))
    return [finding for finding, _ in kept]


def _inside(finding: _Finding, cover: Dict[str, List[Tuple[int, int]]]) -> bool:
    return all(
        any(start <= line and line + finding.size_lines <= end for start, end in cover.get(path, ()))
        for path, line in finding.places
    )


def _redundant_lines(findings: List[_Finding]) -> int:
    """Lines that repeat an earlier place of some finding, each counted once."""
    copies: Dict[str, list] = defaultdict(list)
    for finding in findings:
        for number, (path, line) in enumerate(finding.places[1:], start=1):
            copies[path].append((line, line + finding.size_at(number)))
    return sum(end - start for ranges in copies.values() for start, end in _union(ranges))


def _read(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="ignore") as handle:
        return handle.read()


def _load_previews(findings: List[_Finding]) -> None:
    """Fill each finding's preview from its first place, reading each such file once."""
    current, content = None, ""
    for finding in sorted(findings, key=lambda f: f.places[0][0]):
        path, line = finding.places[0]
        if path != current:
            current = path
            try:
                content = _read(path)
            except OSError as exc:
                logger.error("Error reading %s for a preview: %s", path, exc)
                content = ""
        function = finding.signature.startswith("func_")
        lines = content.split("\n") if function else content.splitlines()  # as each was numbered
        text = "\n".join(lines[line - 1 : line - 1 + finding.size_lines])
        finding.preview = (text.strip() if function else text)[: _PREVIEW_CHARS + 1]


class _Collector:
    """Hashes of blocks and functions over the files given to it."""

    def __init__(self, block_lines: int):
        self.block_lines = block_lines
        self.blocks: Dict[bytes, List[Place]] = defaultdict(list)
        self.functions: Dict[bytes, List[Place]] = defaultdict(list)
        self.function_lines: Dict[Place, int] = {}

    def read_file(self, path: str) -> None:
        content = _read(path)
        self._add_blocks(content, path)
        self._add_functions(content, path)

    def _add_blocks(self, content: str, path: str) -> None:
        lines, size = content.splitlines(), self.block_lines
        for i in range(len(lines) - size + 1):
            normalized = _normalize("\n".join(lines[i : i + size]))
            if len(normalized) <= _MIN_BLOCK_CHARS:  # trivial
                continue
            places = self.blocks[hashlib.sha256(normalized.encode()).digest()]
            if places and places[-1][0] == path and i + 1 < places[-1][1] + size:
                continue  # overlaps the place just recorded in this file
            places.append((path, i + 1))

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
            digest = hashlib.sha256(_normalize(source).encode()).digest()
            self.functions[digest].append((path, node.lineno))
            self.function_lines[(path, node.lineno)] = node.end_lineno - node.lineno + 1

    def report(self, files: FileCounts) -> Dict[str, Any]:
        blocks = _drop_contained(_merge_windows(self.blocks, self.block_lines))
        functions = []
        for digest, places in self.functions.items():
            if len(places) > 1:
                sizes = [self.function_lines[place] for place in places]
                functions.append(_Finding(places, sizes[0], f"func_{digest.hex()}", sizes=sizes))
        found = blocks + functions
        for findings in (blocks, functions):
            findings.sort(key=lambda f: f.saved_lines, reverse=True)
        shown = blocks[:MAX_FINDINGS], functions[:MAX_FINDINGS]
        _load_previews(shown[0] + shown[1])
        return {
            "total_duplicates": len(found),
            "code_block_duplicates": [f.to_dict() for f in shown[0]],
            "function_duplicates": [f.to_dict() for f in shown[1]],
            "potential_savings": {
                "lines_of_code": _redundant_lines(found),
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
            await asyncio.to_thread(collector.read_file, path)
            files.read += 1
        except FileNotFoundError:  # deleted since the folder was listed
            files.removed += 1
        except Exception as exc:
            logger.error("Error analyzing %s: %s", path, exc)
            files.not_read += 1
    if files.not_read and not files.read:
        raise CodeIndexError("No file could be read")
    return await asyncio.to_thread(collector.report, files)
