#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""
Performance Fix Agent - Console.log Cleanup Tool
Intelligently removes console.log statements from production code
while preserving important console methods and handling edge cases.
"""

# isort: off
import _bootstrap  # noqa: F401  # one import-path home for the scripts (#19913)

# isort: on
import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from tool_base import ConsoleLogToolBase

from autobot_shared.ssot_config import config

# ``--replace-with-dev-logging`` wraps a call in this guard instead of deleting it. ``import.meta`` is only valid in
# ES modules, so the mode rewrites .ts / .mjs files and the <script> block of .vue files only, and only a call in
# STATEMENT position (never an arrow-expression body, a ``??`` operand or a .vue <template>) (#12678).
DEV_LOG_GUARD = "import.meta.env.DEV && "
GUARDABLE_SUFFIXES = frozenset({".ts", ".mjs", ".vue"})
_VUE_SCRIPT = re.compile(r"<script\b[^>]*>(.*?)</script[^>]*>", re.DOTALL | re.IGNORECASE)
# A line ending in one of these continues an expression, so the next line is not statement position.
_CONTINUATION_ENDS = ("=>", "??", "&&", "||", "=", "(", ",", "?", "+", "-", "*")
# ``--dev-mode`` keeps a call already behind a POSITIVE dev check only (``DEV &&``, ``if (DEV)``); prod-only
# checks (``if (!import.meta.env.DEV)``, ``NODE_ENV === 'production'``) are not dev code and are removed.
_DEV_COND = (
    r"(?:import\.meta\.env\.DEV|process\.env\.NODE_ENV\s*"
    r"(?:!==?\s*['\"]production['\"]|===?\s*['\"]development['\"]))"
)
# A leading positive term may be ANDed with more terms (``if (DEV && verbose)``); ``||`` is excluded (not dev-only).
_DEV_IF_COND = rf"{_DEV_COND}(?:\s*&&[^()|?]*)?"
_DEV_GUARDED_BEFORE = re.compile(rf"(?:\bif\s*\(\s*{_DEV_IF_COND}\s*\)\s*\{{?\s*|{_DEV_COND}\s*&&\s*)$")
# A one-statement guard directly in front of a call being REMOVED goes with it: ``if (<cond>) console.log(..)`` and
# ``<dev/prod check> && console.log(..)`` would otherwise leave an unfinished ``if`` / a dangling ``&&`` that makes
# the NEXT statement conditional.
_STATEMENT_GUARD_BEFORE = re.compile(
    r"(?:\bif\s*\((?:[^()\n]|\([^()\n]*\))*\)\s*"
    r"|(?:!\s*)?(?:import\.meta\.env\.(?:DEV|PROD)|process\.env\.NODE_ENV\s*[!=]==?\s*['\"]\w+['\"])\s*&&\s*)$"
)
# A multi-line ``if (<dev check>) {`` opener: calls until its closing brace are dev code.
_DEV_BLOCK_OPEN = re.compile(rf"^\s*if\s*\(\s*{_DEV_IF_COND}\s*\)\s*\{{\s*$")
# ``if (<dev check>)`` alone on a line: the statement on the next non-blank line is the guarded body.
_DEV_UNBRACED_OPEN = re.compile(rf"^\s*if\s*\(\s*{_DEV_IF_COND}\s*\)\s*$")
# String / template literals and comments, dropped before counting structural braces.
_BRACE_NOISE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`|/\*.*?\*/|//.*")


def _brace_delta(line: str) -> int:
    """Net structural ``{`` minus ``}`` on a line, ignoring braces inside strings and comments."""
    code = _BRACE_NOISE.sub("", line)
    return code.count("{") - code.count("}")


def _dev_block_lines(lines: List[str]) -> set:
    """Indexes of lines inside a multi-line ``if (<dev check>) { ... }`` block or an unbraced one-statement body."""
    inside: set = set()
    i = 0
    while i < len(lines):
        if _DEV_UNBRACED_OPEN.match(lines[i]):
            nxt = i + 1
            while nxt < len(lines) and not lines[nxt].strip():
                nxt += 1
            if nxt < len(lines):
                inside.add(nxt)
            i = nxt
            continue
        if not _DEV_BLOCK_OPEN.match(lines[i]):
            i += 1
            continue
        depth, i = 1, i + 1
        while i < len(lines) and depth > 0:
            if depth == 1 and lines[i].lstrip().startswith("}"):
                depth = 0  # the block's own closing brace, even in ``} else {``
            else:
                depth += _brace_delta(lines[i])
                if depth > 0:
                    inside.add(i)
            i += 1
    return inside


def _with_statement_guard(content: str, line_start: int, start: int, end: int, match: str) -> Tuple[int, str]:
    """Widen a call span to the one-statement guard right before it on its line (see ``_STATEMENT_GUARD_BEFORE``)."""
    guard = _STATEMENT_GUARD_BEFORE.search(content[line_start:start])
    return (line_start + guard.start(), content[line_start + guard.start() : end]) if guard else (start, match)


_ELSE_TAIL = re.compile(r"(?:^|[^\w$.])else$")


def _follows_else(content: str, start: int) -> bool:
    """True when the text right before ``start`` is a bare ``else`` (the call is its whole body)."""
    return bool(_ELSE_TAIL.search(content[max(0, start - 64) : start].rstrip()))


_AFTER_CALL_GAP = re.compile(r"(?:\s+|//[^\n]*|/\*.*?\*/)*", re.DOTALL)
# Tokens that continue an expression across a newline (no ASI): operators, member access, call / index / template.
_CONTINUATION_STARTS = "=!<>&|?+-*/%^.,:([`"


def _ends_statement(content: str, end: int) -> bool:
    """True when the call ending at ``end`` is a whole statement: ``;`` / ``}`` / EOF, or a newline then a new one."""
    if content[end - 1 : end] == ";":
        return True
    gap = _AFTER_CALL_GAP.match(content, end)
    nxt = content[gap.end() : gap.end() + 1]
    if not nxt or nxt in ";}":
        return True
    return "\n" in gap.group() and nxt not in _CONTINUATION_STARTS


class ConsoleLogCleaner(ConsoleLogToolBase):
    """Removes console.log statements from JavaScript/TypeScript/Vue files.

    Issue #12660: create_backup/process_file/cli_main now live on
    ``ConsoleLogToolBase``; this class only provides the console.log
    removal logic and the performance_optimizer.py-specific report text
    and extra CLI flags.
    """

    ARG_DESCRIPTION = "Remove console.log statements from JavaScript/TypeScript/Vue files"
    PROJECT_PATH_HELP = "Path to the project root or specific directory to clean"
    TARGET_DIR_HELP = "Specific directory to clean (e.g., src/)"
    REPORT_HELP = "Path for the cleanup report"
    REPORT_COUNT_KEY = "console_logs_removed"
    ERROR_MESSAGE = "File optimization failed"
    BACKUP_DIR_NAME = ".console-cleanup-backups"

    def __init__(self, project_root: str, backup_dir: str = None):
        super().__init__(project_root, backup_dir)
        self.dev_mode = False
        self.replace_with_dev_logging = False

        # Console methods to preserve
        self.preserve_methods = {
            "console.error",
            "console.warn",
            "console.info",
            "console.debug",
            "console.table",
            "console.trace",
            "console.assert",
            "console.time",
            "console.timeEnd",
            "console.group",
            "console.groupEnd",
            "console.groupCollapsed",
        }

    def _resolve_console_log_match(
        self, content: str, line: str, line_start_pos: int, match: "re.Match"
    ) -> Tuple[int, int, str] | None:
        """Resolve a single console.log match to its full (start, end, text) span. Issue #1183."""
        start_pos = line_start_pos + match.start()
        paren_count = 1
        search_pos = match.end()
        while search_pos < len(line) and paren_count > 0:
            char = line[search_pos]
            if char == "(":
                paren_count += 1
            elif char == ")":
                paren_count -= 1
            search_pos += 1
        if paren_count == 0:
            end_pos = line_start_pos + search_pos
            if search_pos < len(line) and line[search_pos] == ";":
                end_pos += 1
            return (start_pos, end_pos, content[start_pos:end_pos])
        multiline = self.find_multiline_console_log(content, start_pos)
        return multiline

    def find_console_logs(self, content: str) -> List[Tuple[int, int, str]]:
        """Find all console.log statements in content."""
        console_logs = []
        lines = content.split("\n")
        keep_flags = self.dev_mode or self.replace_with_dev_logging
        dev_block = _dev_block_lines(lines) if keep_flags else set()
        current_pos = 0
        for line_num, line in enumerate(lines):
            line_start_pos = current_pos
            current_pos += len(line) + 1  # +1 for newline
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("/*"):
                continue
            for match in re.finditer(r"console\s*\.\s*log\s*\(", line):
                before_match = line[: match.start()]
                if self.is_in_string_or_comment_on_line(before_match, line):
                    continue
                if keep_flags and (line_num in dev_block or self._keeps_dev_guarded(before_match)):
                    continue
                result = self._resolve_console_log_match(content, line, line_start_pos, match)
                if result:
                    console_logs.append(result)
        return console_logs

    def _keeps_dev_guarded(self, before_match: str) -> bool:
        """True when the call already sits behind a positive dev check and a dev flag asks to keep it (#12678)."""
        if not (self.dev_mode or self.replace_with_dev_logging):
            return False
        found = _DEV_GUARDED_BEFORE.search(before_match)
        # ``!import.meta.env.DEV && log()`` is a PROD-only call: the suffix matches, the negation says otherwise.
        return bool(found) and not before_match[: found.start()].rstrip().endswith("!")

    def is_in_string_or_comment_on_line(self, before_text: str, full_line: str) -> bool:
        """Check if position is inside string or comment on current line."""
        # Check for single-line comment
        if "//" in full_line:
            comment_pos = full_line.find("//")
            if comment_pos < len(before_text):
                return True

        # Simple string check - count unescaped quotes
        single_quotes = 0
        double_quotes = 0
        i = 0
        while i < len(before_text):
            if before_text[i] == "'" and (i == 0 or before_text[i - 1] != "\\"):
                single_quotes += 1
            elif before_text[i] == '"' and (i == 0 or before_text[i - 1] != "\\"):
                double_quotes += 1
            i += 1

        return single_quotes % 2 == 1 or double_quotes % 2 == 1

    def find_multiline_console_log(self, content: str, start_pos: int) -> Tuple[int, int, str]:
        """Find multiline console.log statement."""
        # Simple approach: look for next semicolon or end of block
        search_pos = start_pos
        paren_count = 0
        in_string = False
        string_char = None

        while search_pos < len(content):
            char = content[search_pos]

            if not in_string:
                if char in ['"', "'", "`"]:
                    in_string = True
                    string_char = char
                elif char == "(":
                    paren_count += 1
                elif char == ")":
                    paren_count -= 1
                    if paren_count == 0:
                        # Found end of console.log
                        end_pos = search_pos + 1
                        # Check for semicolon
                        if end_pos < len(content) and content[end_pos] == ";":
                            end_pos += 1
                        return (start_pos, end_pos, content[start_pos:end_pos])
            else:
                if char == string_char and (search_pos == 0 or content[search_pos - 1] != "\\"):
                    in_string = False
                    string_char = None

            search_pos += 1

        return None

    def is_in_comment_or_string(self, content: str, position: int) -> bool:
        """Check if position is inside a comment or string."""
        # Simple check for common cases
        before = content[:position]

        # Check if in single-line comment
        last_newline = before.rfind("\n")
        line_before = before[last_newline:] if last_newline != -1 else before
        if "//" in line_before:
            comment_start = line_before.find("//")
            if comment_start < len(line_before) - len("console"):
                return True

        # Check if in multi-line comment
        open_comment = before.count("/*")
        close_comment = before.count("*/")
        if open_comment > close_comment:
            return True

        # Check if in string (basic check)
        # Count quotes before position
        single_quotes = before.count("'") - before.count("\\'")
        double_quotes = before.count('"') - before.count('\\"')
        backticks = before.count("`")

        if single_quotes % 2 == 1 or double_quotes % 2 == 1 or backticks % 2 == 1:
            return True

        return False

    def remove_console_logs(self, content: str, file_path: Path) -> Tuple[str, int]:
        """Remove console.log statements from content."""
        console_logs = self.find_console_logs(content)

        if not console_logs:
            return content, 0

        # Sort by position (descending) to remove from end to start
        console_logs.sort(key=lambda x: x[0], reverse=True)

        modified_content = content
        removed_count = 0
        removed_details = []

        for start, end, match in console_logs:
            # Check if it's a standalone statement
            # Look for preceding whitespace to maintain formatting
            line_start = content.rfind("\n", 0, start) + 1
            start, match = _with_statement_guard(content, line_start, start, end, match)

            # Check if entire line is just the console.log
            line_end = content.find("\n", end)
            if line_end == -1:
                line_end = len(content)

            line_content = content[line_start:line_end].strip()

            if _follows_else(content, start):
                # ``else <call>``: the call is the else body; deleting it would make the NEXT statement the body
                modified_content = modified_content[:start] + "{}" + modified_content[end:]
            # If the line only contains the console.log, remove the entire line
            elif line_content == match.strip() or line_content == match.strip().rstrip(";"):
                # Remove entire line including newline
                if line_end < len(content):
                    modified_content = modified_content[:line_start] + modified_content[line_end + 1 :]
                else:
                    # Last line, just remove from line start
                    modified_content = modified_content[:line_start].rstrip() + "\n"
            else:
                # Just remove the console.log statement
                modified_content = modified_content[:start] + modified_content[end:]

            removed_count += 1

            # Extract what was being logged for report
            log_content = match[match.find("(") + 1 : match.rfind(")")].strip()
            if len(log_content) > 50:
                log_content = log_content[:50] + "..."

            removed_details.append({"line": content[:start].count("\n") + 1, "content": log_content})

        # Store details for report
        if removed_count > 0:
            self.report["details"].append(
                {
                    "file": str(file_path.relative_to(self.project_root)),
                    "removed_count": removed_count,
                    "removed_logs": removed_details,
                }
            )

        return modified_content, removed_count

    def _transform_content(self, content: str, file_path: Path) -> Tuple[str, int]:
        """Hook for ``ConsoleLogToolBase.process_file``: remove (or, with the flag, guard) console.logs."""
        if self.replace_with_dev_logging:
            return self.guard_console_logs(content, file_path)
        return self.remove_console_logs(content, file_path)

    @staticmethod
    def _guardable_ranges(content: str, file_path: Path) -> List[Tuple[int, int]]:
        """Spans where ``import.meta`` is valid: .ts/.mjs whole file, .vue ``<script>`` blocks only."""
        if file_path.suffix not in GUARDABLE_SUFFIXES:
            return []
        if file_path.suffix != ".vue":
            return [(0, len(content))]
        return [m.span(1) for m in _VUE_SCRIPT.finditer(content)]

    @staticmethod
    def _is_guardable_call(content: str, start: int, end: int) -> bool:
        """True when the call at ``start``..``end`` is a statement a ``DEV &&`` prefix cannot break (#12678)."""
        if not _ends_statement(content, end):
            return False
        line_start = content.rfind("\n", 0, start) + 1
        line_end = content.find("\n", start)
        if "??" in content[line_start : len(content) if line_end == -1 else line_end]:
            return False
        before = content[line_start:start].strip()
        if before:
            return before[-1] in ";{"
        return not content[:line_start].rstrip().endswith(_CONTINUATION_ENDS)

    def guard_console_logs(self, content: str, file_path: Path) -> Tuple[str, int]:
        """Prefix statement-position console.log calls with the dev-only guard instead of deleting them (#12678)."""
        ranges = self._guardable_ranges(content, file_path)
        spans = sorted(self.find_console_logs(content), key=lambda span: span[0], reverse=True)
        spans = [
            s
            for s in spans
            if any(lo <= s[0] < hi for lo, hi in ranges) and self._is_guardable_call(content, s[0], s[1])
        ]
        for start, _end, _text in spans:
            content = content[:start] + DEV_LOG_GUARD + content[start:]
        return content, len(spans)

    def run_project(self, target_dir: str = None) -> Dict:
        """Hook for ``ConsoleLogToolBase.cli_main``."""
        return self.clean_project(target_dir)

    def clean_project(self, target_dir: str = None) -> Dict:
        """Clean console.logs from entire project or specific directory."""
        search_root = Path(target_dir) if target_dir else self.project_root

        print(f"🔍 Scanning for console.log statements in: {search_root}")  # noqa: print
        print(f"📁 Backups will be saved to: {self.backup_dir}")  # noqa: print

        # Find all files to process
        files_to_process = []
        for ext in self.target_extensions:
            for file_path in search_root.rglob(f"*{ext}"):
                if self.should_process_file(file_path):
                    files_to_process.append(file_path)

        print(f"\n📊 Found {len(files_to_process)} files to analyze")  # noqa: print

        # Process each file
        for i, file_path in enumerate(files_to_process, 1):
            print(  # noqa: print
                f"\r⚡ Processing file {i}/{len(files_to_process)}: {file_path.name}",
                end="",
                flush=True,
            )

            self.report["files_processed"] += 1
            if self.process_file(file_path):
                self.report["files_modified"] += 1

        print("\n✅ Console.log cleanup completed!")  # noqa: print

        return self.report

    def _build_files_and_errors_section(self) -> str:
        """Build the modified-files and errors sections of the report. Issue #1183."""
        content = ""
        for detail in sorted(self.report["details"], key=lambda x: x["removed_count"], reverse=True):
            content += f"\n### {detail['file']}\n"
            content += f"- Removed {detail['removed_count']} console.log statements\n"
            content += "- Locations:\n"
            for log in detail["removed_logs"][:5]:
                content += f"  - Line {log['line']}: `{log['content']}`\n"
            if len(detail["removed_logs"]) > 5:
                content += f"  - ... and {len(detail['removed_logs']) - 5} more\n"
        if self.report["errors"]:
            content += "\n## Errors\n"
            for error in self.report["errors"]:
                content += f"- **{error['file']}**: {error['error']}\n"
        return content

    def generate_report(self, output_file: str = None) -> None:
        """Generate detailed cleanup report."""
        r = self.report
        report_content = (
            f"\n# Console.log Cleanup Report\nGenerated: {r['timestamp']}\n\n"
            f"## Summary\n"
            f"- **Files Processed**: {r['files_processed']}\n"
            f"- **Files Modified**: {r['files_modified']}\n"
            f"- **Console.logs Removed**: {r['console_logs_removed']}\n"
            f"- **Errors**: {len(r['errors'])}\n\n"
            f"## Performance Impact\n"
            f"- **Estimated Size Reduction**: ~{r['console_logs_removed'] * 50} bytes\n"
            f"- **Runtime Performance**: Improved (no console output overhead)\n"
            f"- **Production Build**: Cleaner, more professional\n\n"
            f"## Files Modified\n"
        )
        report_content += self._build_files_and_errors_section()
        report_content += (
            "\n## Recommendations\n"
            "1. **Use a Logger**: Consider using a proper logging library with levels\n"
            "2. **Environment-based Logging**: Use conditional logging based on NODE_ENV\n"
            "3. **ESLint Rule**: Add `no-console` rule to prevent future console.logs\n"
            "4. **Build-time Removal**: Consider using webpack/rollup plugins\n\n"
            f"## Backup Location\nAll modified files have been backed up to: `{self.backup_dir}`\n"
        )
        report_path = Path(output_file) if output_file else self.project_root / "console-cleanup-report.md"
        with open(report_path, "w", encoding="utf-8") as f:
            f.write(report_content)
        print(f"\n📄 Report saved to: {report_path}")  # noqa: print
        json_report_path = report_path.with_suffix(".json")
        with open(json_report_path, "w", encoding="utf-8") as f:
            json.dump(self.report, f, indent=2)
        print(f"📊 JSON report saved to: {json_report_path}")  # noqa: print

    def _apply_cli_args(self, args: argparse.Namespace) -> None:
        """Receive the flags declared in :meth:`_extra_cli_args` (#12678).

        ``--dry-run`` is honoured by ``ConsoleLogToolBase.process_file``, which
        reports what would change without writing. ``--dev-mode`` keeps console
        calls already behind an environment check (the other console methods are
        never removed); ``--replace-with-dev-logging`` guards the calls with that
        check instead of deleting them.
        """
        super()._apply_cli_args(args)
        self.dev_mode = bool(getattr(args, "dev_mode", False))
        self.replace_with_dev_logging = bool(getattr(args, "replace_with_dev_logging", False))
        if self.dry_run:
            print("🔎 Dry run: no files will be modified")  # noqa: print

    @classmethod
    def _extra_cli_args(cls, parser: argparse.ArgumentParser) -> None:
        """Hook for ``ConsoleLogToolBase.cli_main``: cleanup-specific flags."""
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be removed without making changes",
        )
        parser.add_argument(
            "--dev-mode",
            action="store_true",
            help=(
                "Development mode - keep console.log calls already behind a positive dev check "
                "(`import.meta.env.DEV &&`, `if (import.meta.env.DEV)`, `if (import.meta.env.DEV) {` blocks, "
                "NODE_ENV !== 'production' / === 'development'); prod-only checks are removed "
                "(console.error, console.warn, etc. are never removed)"
            ),
        )
        parser.add_argument(
            "--replace-with-dev-logging",
            action="store_true",
            help=(
                "Guard console.log calls with a dev-only environment check instead of deleting them. Only "
                "statement-position calls in .ts/.mjs files and .vue <script> blocks are guarded (import.meta "
                "must be valid); arrow-expression bodies, ?? operands, .vue <template> and .js/.cjs files are "
                "left unchanged. A call inside a multi-line `if (import.meta.env.DEV) {` block is kept."
            ),
        )

    def _print_cli_summary(self, report: Dict) -> None:
        """Hook for ``ConsoleLogToolBase.cli_main``."""
        print(f"\n🎉 Cleanup Complete!")  # noqa: print
        print(f"   - Removed {report['console_logs_removed']} console.log statements")  # noqa: print
        print(f"   - Modified {report['files_modified']} files")  # noqa: print
        print(f"   - Backups saved to: {self.backup_dir}")  # noqa: print


def main():
    """Main entry point for the console.log cleanup tool."""
    ConsoleLogCleaner.cli_main()


if __name__ == "__main__":
    # If run directly without arguments, use AutoBot defaults
    if len(sys.argv) == 1:
        # Default to AutoBot frontend directory
        project_root = config.base_dir  # noqa: ssot-path
        target_dir = "autobot-frontend/src"

        print("🚀 AutoBot Console.log Performance Fix Agent")  # noqa: print
        print("=" * 50)  # noqa: print

        cleaner = ConsoleLogCleaner(project_root)
        report = cleaner.clean_project(os.path.join(project_root, target_dir))
        cleaner.generate_report()
    else:
        main()
