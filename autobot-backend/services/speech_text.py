# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A text made ready for speaking (#21364): what the engine gets, never what the page is shown.

Code blocks are dropped, markdown is removed, and a URL or a file path is said as a few words of the request's
language. The page drops code blocks too, before it cuts a reply into sentences; the cases both sides must agree on
are in ``autobot-frontend/src/utils/__tests__/fixtures/speechShaping.json``.

Numbers, dates and abbreviations are not expanded, and there is no per-word pronunciation override: the engine's
``generate_audio`` takes plain text only, so there is nowhere to put phonemes.

Every pattern here stays linear on a long input: the length limit is a setting of up to 100000 characters.
"""

import re
from functools import lru_cache

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

#: The words said for (a URL, a file path), per language. A language not listed keeps both as written.
_PLACEHOLDERS = {
    "ar": ("رابط", "مسار ملف"),
    "de": ("ein Link", "ein Dateipfad"),
    "en": ("a link", "a file path"),
    "es": ("un enlace", "una ruta de archivo"),
    "fa": ("یک پیوند", "یک مسیر فایل"),
    "fr": ("un lien", "un chemin de fichier"),
    "he": ("קישור", "נתיב קובץ"),
    "lv": ("saite", "faila ceļš"),
    "pl": ("link", "ścieżka pliku"),
    "pt": ("um link", "um caminho de arquivo"),
    "ur": ("ایک لنک", "ایک فائل پاتھ"),
}

# A fence line per CommonMark: up to 3 spaces of indent, then 3+ backticks or tildes, then the info string.
_FENCE_LINE = re.compile(r"[ \t]{0,3}(`{3,}|~{3,})(.*)")
_LIST_ITEM = re.compile(r"[ \t]*(?:[-*+]|[0-9]+[.)])[ \t]+")
# The address may hold a bracket pair ("?f[0]=1") that does not itself open a link.
_LINK = re.compile(r"!?\[([^\[\]]*)\]\((?:[^)\[]|\[[^\[\]()]*\](?!\())*\)")
_INLINE_CODE = re.compile(r"`([^`]*)`")
# What a URL or a path is made of: Latin letters, with their marks, and digits. A letter of another script ends one,
# so a name written against it is found, and that script's slash-joined words are never read as a path.
_LETTER = r"A-Za-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F\u0300-\u036F\u1E00-\u1EFF"
_WORD = _LETTER + "0-9_"
_URL = re.compile(rf"(?<![{_WORD}])(?:https?://|www\.)[^\s<>()]+[^\s<>().,;:!?'\"]", re.IGNORECASE)
_CODE_EXT = (
    "py|pyi|ts|tsx|js|jsx|mjs|cjs|vue|json|ya?ml|toml|ini|cfg|md|sh|bash|rs|go|java|kt|c|h|cpp|hpp|cs|rb|php"
    "|css|scss|html|sql|lock|log|env"
)
# A token with 2+ slashes, a rooted or relative prefix, a code-file extension, or a Windows drive path.
# One bare slash ("and/or", "24/7") is prose and stays.
_PATH = re.compile(
    rf"(?<![{_WORD}/.-])(?:(?:~|\.{{1,2}})?/(?:[{_WORD}.-]+/)*[{_WORD}.-]*[{_WORD}-]"
    rf"|[{_WORD}.-]+(?:/[{_WORD}.-]+)+/[{_WORD}.-]*[{_WORD}-]"
    rf"|(?:[{_WORD}.-]+/)*[{_WORD}-][{_WORD}.-]*\.(?:{_CODE_EXT})"
    rf"|[A-Za-z]:\\(?:[{_WORD}.-]+\\)*[{_WORD}.-]*[{_WORD}-])(?![{_WORD}/\\])"
)
# Path-shaped but said as prose: "Node.js", a bare "/etc", a date.
_PROSE_TOKEN = re.compile(rf"[A-Z][a-z]+\.js|/[{_WORD}]*|[0-9/.-]+")
# And slash-joined words ("he/she"). With a hyphen they are prose only when a letter is not ASCII, as in
# "e-pasts/tālrunis/adrese"; "my-app/src/lib" is a path.
_SLASHED_WORDS = re.compile(rf"[{_LETTER}]+(?:-[{_LETTER}]+)*(?:/[{_LETTER}]+(?:-[{_LETTER}]+)*)+")
_RULE_LINE = re.compile(r"^[ \t]*[-*_]{3,}[ \t]*$", re.MULTILINE)
# What opens a line and is not said: heading, quote and list markers, and a fence run left by an earlier rule.
_LINE_PREFIX = re.compile(r"^(?:[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|`{3,}|~{3,}))+", re.MULTILINE)
# A list number: one or two digits. A year or an ordinal alone ("2024. gadā", "3. vieta") is a word of the text.
_LIST_NUMBER = re.compile(r"^[ \t]*[0-9]{1,2}[.)][ \t]+", re.MULTILINE)
_MARKERS = re.compile(r"[*_~]+")
_JOINED_SENTENCES = re.compile(r"([a-z])([.!?])([A-Z])")  # "now.Right" -> "now. Right"
#: Passes over the markdown rules: removing one mark can uncover another.
_PASSES = 3


class _Blocks:
    """Which lines are code: fenced blocks and, conservatively, indented ones (#17953)."""

    def __init__(self) -> None:
        self.fence = ""
        self.prev_blank = False  # the first line is not code for being indented
        self.list_col: int | None = None  # content column of the open list item
        self.code_col: int | None = None  # indent that keeps the open indented block going

    def keeps(self, line: str) -> bool:
        """Whether *line*, the next one of the text, is spoken."""
        match = _FENCE_LINE.fullmatch(line)
        if self.fence:
            if match and match[1].startswith(self.fence) and not match[2].strip():
                self.fence = ""
            self._indented(line, eligible=False)
            return False
        opens = self.code_col is None and match is not None and not (match[1][0] == "`" and "`" in match[2])
        if opens:
            self.fence = match[1]
        return self._indented(line, eligible=not opens) and not opens

    def _indented(self, line: str, eligible: bool) -> bool:
        """Record *line*; False while it belongs to an indented code block."""
        blank = not line.strip()
        indent = len(line[: len(line) - len(line.lstrip(" \t"))].expandtabs(4))
        if self.code_col is not None and not blank and indent < self.code_col:
            self.code_col = None
        code_at = (self.list_col or 0) + 4
        if self.code_col is None and eligible and self.prev_blank and not blank and indent >= code_at:
            self.code_col = code_at
        if not blank and self.code_col is None:
            item = _LIST_ITEM.match(line)
            inside = self.list_col is not None and indent >= self.list_col
            self.list_col = len(item[0].expandtabs(4)) if item else (self.list_col if inside else None)
        self.prev_blank = blank
        return self.code_col is None


def _without_code(text: str) -> str:
    """The lines of *text* that are not code, without their indentation."""
    blocks = _Blocks()
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.lstrip(" \t") for line in lines if blocks.keeps(line))


def _marker_run(match: re.Match) -> str:
    """Drop a run of ``* _ ~`` that opens or closes a word; one inside a word or on its own stays."""
    text = match.string
    left = text[match.start() - 1] if match.start() else ""
    right = text[match.end() : match.end() + 1]
    opens = not left.isalnum() and bool(right.strip())
    closes = bool(left.strip()) and not right.isalnum()
    return "" if opens or closes else match[0]


def _path_words(match: re.Match, path: str) -> str:
    """The words for a path-shaped token, or the token itself where it reads as prose."""
    token = match[0]
    words = _SLASHED_WORDS.fullmatch(token) and (not token.isascii() or "-" not in token)
    return token if words or _PROSE_TOKEN.fullmatch(token) else path


def _without_list_numbers(text: str) -> str:
    """*text* without its list numbers, which take two numbered lines: one alone may be what is being said."""
    return _LIST_NUMBER.sub("", text) if len(_LIST_NUMBER.findall(text)) > 1 else text


def _without_markdown(text: str, words: tuple[str, str] | None) -> str:
    """One pass of the markdown, URL and path rules, as one line."""
    text = _LINK.sub(r"\1", text)
    text = _INLINE_CODE.sub(r"\1", text).replace("`", "")
    if words:
        url, path = words
        text = _URL.sub(lambda _: url, text)
        text = _PATH.sub(lambda m: _path_words(m, path), text)
    text = _without_list_numbers(_LINE_PREFIX.sub("", _RULE_LINE.sub("", text)))
    text = _JOINED_SENTENCES.sub(r"\1\2 \3", _MARKERS.sub(_marker_run, text))
    return " ".join(text.split())


@lru_cache(maxsize=256)
def _say_no_words(language: str) -> None:
    """One log line for a language whose URLs and paths are left as written."""
    logger.info("No speech placeholders for language %r: URLs and file paths are spoken as written", language)


def placeholders(language: str) -> tuple[str, str] | None:
    """The words for (a URL, a file path) in *language*, or None: another language's are never used."""
    base = language.strip().lower().replace("_", "-").split("-")[0]
    words = _PLACEHOLDERS.get(base)
    if words is None:  # the caller's own string is not logged unless it reads as a language code
        _say_no_words(base if len(base) <= 3 and base.isascii() and base.isalpha() else "")
    return words


def shape(text: str, words: tuple[str, str] | None) -> str:
    """*text* as it is to be spoken; ``""`` when nothing in it can be said. Shaping the result again keeps it."""
    shaped = _without_code(text)
    for _ in range(_PASSES):
        previous, shaped = shaped, _without_markdown(shaped, words)
        if shaped == previous:
            break
    return shaped if any(char.isalnum() for char in shaped) else ""
