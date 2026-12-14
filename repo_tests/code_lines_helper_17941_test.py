# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Controls for the shared comment stripper (#17941).

Every syntax `_code_lines` claims to handle gets a control here, and the
headline case gets its own test: a file whose **comment contains the exact
literal a guard is searching for**. That is the defect the module exists to
prevent, so it is asserted directly rather than implied by the unit tests.

The permissive direction matters as much as the strict one. A stripper that
removed too much would make guards pass over code they never read, which is
the same failure wearing the opposite sign -- so each case below pins what
survives, not only what is removed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.lint._comment_syntax import (
    SCRIPT_ELEMENT,
    SCRIPT_ELEMENT_FLAGS,
    CodeLine,
    code_lines,
    code_text,
    markers_for,
    strip_html_and_block_comments,
    strip_html_comments,
    strip_trailing_comment,
    unterminated_construct,
)

# ---------------------------------------------------------------------------
# The headline case: prose must not satisfy a search
# ---------------------------------------------------------------------------

#: A shell script whose comment spells the forbidden construct and whose code
#: does not use it. This is witness 1 of #17941 reduced to four lines.
_PROSE_NAMES_THE_FORBIDDEN_THING = """\
#!/bin/sh
# Never call `read -r answer` here -- under `curl | bash` stdin is the script.
printf 'continue? '
read -r answer < /dev/tty
"""

#: The same file with the real violation and no comment about it.
_CODE_USES_THE_FORBIDDEN_THING = """\
#!/bin/sh
printf 'continue? '
read -r answer
"""


def test_a_comment_naming_the_literal_does_not_satisfy_a_search() -> None:
    """#17941 in one assertion."""
    prose = code_text(_PROSE_NAMES_THE_FORBIDDEN_THING, name="install.sh")
    assert "Never call" not in prose, "the comment survived the stripper, so a guard would still match it"
    assert "read -r answer < /dev/tty" in prose, "the real code was removed -- the guard would now read nothing"


def test_the_stripper_does_not_hide_the_real_violation() -> None:
    """The permissive-direction control: removing prose must not remove code.

    Without this, `return ""` satisfies the test above -- the cheapest way to
    stop matching a comment is to stop reading the file.
    """
    code = code_text(_CODE_USES_THE_FORBIDDEN_THING, name="install.sh")
    assert "read -r answer" in code


# ---------------------------------------------------------------------------
# One control per syntax claimed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,name,source,present,absent",
    [
        ("python hash", "x.py", "# secret_token here\nvalue = 1\n", "value = 1", "secret_token"),
        ("shell hash", "x.sh", "# rm -rf / is forbidden\necho ok\n", "echo ok", "rm -rf"),
        ("yaml hash", "x.yml", "# uses: evil/action@v1\njobs: {}\n", "jobs: {}", "evil/action"),
        ("typescript slashes", "x.ts", "// any is banned\nconst a = 1\n", "const a = 1", "any is banned"),
        ("vue slashes", "x.vue", "// console.log banned\nconst b = 2\n", "const b = 2", "console.log"),
        ("no suffix defaults to hash", "pre-push", "# --no-verify is banned\nexec true\n", "exec true", "no-verify"),
        ("toml hash", "x.toml", "# exclude = bad\nname = 'a'\n", "name = 'a'", "exclude = bad"),
    ],
)
def test_each_claimed_syntax_has_a_control(label: str, name: str, source: str, present: str, absent: str) -> None:
    """A syntax listed in `_MARKERS` but untested is a claim, not a capability."""
    text = code_text(source, name=name)
    assert absent not in text, f"{label}: the comment survived"
    assert present in text, f"{label}: the code did not"


def test_an_unknown_suffix_falls_back_to_hash_rather_than_stripping_nothing() -> None:
    """Silently stripping nothing is the dangerous default, so it is asserted."""
    assert markers_for("weird.xyz") == ("#",)
    assert "banned" not in code_text("# banned\nreal = 1\n", name="weird.xyz")


# ---------------------------------------------------------------------------
# Quote awareness -- the reason the private copies refused to do this
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,line,escapes,expected",
    [
        ("plain trailing comment", "echo ok  # trailing", True, "echo ok  "),
        ("hash inside double quotes", 'echo "a # b"', True, 'echo "a # b"'),
        ("hash inside single quotes", "grep '#!/bin/sh' f", True, "grep '#!/bin/sh' f"),
        ("quoted hash then real comment", 'echo "a # b"  # real', True, 'echo "a # b"  '),
        ("escaped hash is data in shell", "echo \\# literal", True, "echo \\# literal"),
        ("escaped hash is not special without escapes", "x = 1  # c", False, "x = 1  "),
        ("apostrophe inside double quotes", 'echo "don\'t # stop"', True, 'echo "don\'t # stop"'),
        ("no comment at all", "value = 1", False, "value = 1"),
    ],
)
def test_trailing_comments_are_stripped_only_outside_quotes(
    label: str, line: str, escapes: bool, expected: str
) -> None:
    """A regex cannot do this, which is why nobody did it seven times over."""
    assert strip_trailing_comment(line, ("#",), escapes=escapes) == expected, label


def test_trailing_stripping_is_opt_in() -> None:
    """The conservative default is what the migrated call sites relied on.

    Heredoc bodies are not parsed, so a `#` inside `<<EOF ... EOF` would be
    treated as a comment. Defaulting to off keeps that unsoundness opt-in.
    """
    source = "echo ok  # trailing\n"
    assert "# trailing" in code_text(source, name="x.sh")
    assert "# trailing" not in code_text(source, name="x.sh", strip_trailing=True)


# ---------------------------------------------------------------------------
# Line continuations
# ---------------------------------------------------------------------------


def test_a_continued_command_is_read_as_one_command() -> None:
    """The phase-validation case: the operator sits on a later physical line.

    A per-physical-line scan sees the line naming the script and never sees an
    operator appended after the redirect two lines below.
    """
    source = "python3 run.py \\\n  --ci-mode \\\n  > out.json || true\n"
    joined = code_lines(source, name="x.sh", join_continuations=True)
    assert len(joined) == 1
    assert "|| true" in joined[0].text and "run.py" in joined[0].text
    assert joined[0].lineno == 1, "the command must be reported where it starts"

    unjoined = code_lines(source, name="x.sh")
    assert not any(
        "run.py" in line.text and "|| true" in line.text for line in unjoined
    ), "without joining, no single physical line carries both -- which is the defect"


def test_line_numbers_survive_comment_removal() -> None:
    """A guard that reports `file:line` needs the original numbering."""
    lines = code_lines("# a\nreal_one = 1\n# b\nreal_two = 2\n", name="x.py")
    assert lines == [CodeLine(2, "real_one = 1"), CodeLine(4, "real_two = 2")]


def test_a_path_supplies_its_own_syntax(tmp_path: Path) -> None:
    """The `Path` form must not need the caller to repeat the file type."""
    path = tmp_path / "thing.ts"
    path.write_text("// banned\nconst a = 1\n", encoding="utf-8")
    assert "banned" not in code_text(path)
    assert "const a = 1" in code_text(path)


# ---------------------------------------------------------------------------
# Block comments -- and the glob that broke the heuristic they replaced
# ---------------------------------------------------------------------------


def test_a_block_comment_is_removed_but_a_glob_in_a_string_is_not() -> None:
    """The exact pair that defeated the anchored-regex approach.

    `import.meta.glob('../locales/*.json')` contains `/*`. An unanchored
    pattern treated it as a comment opener and ate the rest of the file; the
    anchored workaround then could not see a block comment that began after a
    non-space character. Tracking quotes answers both without a heuristic.
    """
    source = (
        "/* locale: 'en' used to be hardcoded here */\n"
        "const mods = import.meta.glob('../locales/*.json')\n"
        "const fallback = 'lv'\n"
    )
    text = code_text(source, name="bootstrap.ts")

    assert "used to be hardcoded" not in text, "the block comment survived"
    assert (
        "import.meta.glob('../locales/*.json')" in text
    ), "the glob was eaten as a comment opener -- this is the failure the anchored regex had"
    assert "const fallback = 'lv'" in text, "everything after the glob was swallowed"


def test_a_block_comment_opening_mid_line_is_still_removed() -> None:
    """What the line-anchored heuristic could not do."""
    text = code_text("const a = 1 /* banned_token */\n", name="x.ts")
    assert "banned_token" not in text
    assert "const a = 1" in text


def test_block_comment_removal_preserves_line_numbering() -> None:
    """A multi-line comment must not shift the lines a guard reports."""
    source = "const a = 1\n/* one\n   two */\nconst b = 2\n"
    lines = code_lines(source, name="x.ts")
    numbers = {line.lineno: line.text.strip() for line in lines}
    assert numbers.get(1) == "const a = 1"
    assert numbers.get(4) == "const b = 2", f"line 4 moved: {numbers}"


def test_a_block_comment_marker_inside_a_string_is_data() -> None:
    """The permissive-direction control for the block scanner."""
    text = code_text('const s = "not /* a comment */ really"\nconst c = 3\n', name="x.ts")
    assert "really" in text, "a block marker inside a string literal was treated as a comment"
    assert "const c = 3" in text


def test_an_apostrophe_in_a_line_comment_does_not_open_a_string_that_hides_later_globs() -> None:
    """The #21509 defect: `worker's` in a `//` comment swallowed the `/**/` of every later glob."""
    source = (
        "// the worker's stdout, and a stray /* opener\n"
        "const g = ['src/**/*.spec.ts'] // don't\n"
        "const after = 1 /* real */\n"
    )
    text = code_text(source, name="x.ts", strip_trailing=True)
    assert "'src/**/*.spec.ts'" in text, f"the glob was eaten: {text!r}"
    assert "const after = 1" in text and "real" not in text, text
    assert "worker" not in text and "don't" not in text


def test_a_double_slash_inside_a_regex_class_is_not_a_line_comment() -> None:
    """The regression against the previous scanner: the real block opener after the regex must still be found."""
    source = "const re = /[//]/; /*\nbanned_token\n*/\nconst z = 1\n"
    text = code_text(source, name="x.ts")
    assert "banned_token" not in text, "the regex's `//` hid the block comment that follows it"
    assert "/[//]/" in text and "const z = 1" in text, "the regex itself must be kept verbatim"


def test_a_double_slash_after_a_division_is_still_a_line_comment() -> None:
    text = code_text("const q = a / b // banned_token\nconst z = 1\n", name="x.ts", strip_trailing=True)
    assert "banned_token" not in text and "const q = a / b" in text and "const z = 1" in text


def test_a_block_comment_between_two_divisions_is_still_stripped() -> None:
    text = code_text("x = 4 / 2 /* banned_token */ / 1\n", name="x.ts")
    assert "banned_token" not in text and "x = 4 / 2" in text and "/ 1" in text


def test_a_quote_inside_a_regex_does_not_open_a_string() -> None:
    source = "const q = /'/; /* banned_token */\nconst s = 'x'\n"
    text = code_text(source, name="x.ts")
    assert "banned_token" not in text, "the regex's quote opened a string that hid the block comment"
    assert "/'/" in text and "const s = 'x'" in text


def test_a_regex_after_a_keyword_or_at_a_line_start_is_read_as_a_regex() -> None:
    assert "banned_token" not in code_text("function f() { return /[//]/ } /* banned_token */\n", name="x.ts")
    assert "banned_token" not in code_text("/[//]/.test(a) /* banned_token */\n", name="x.ts")


def test_a_slash_with_no_closing_slash_on_its_line_is_a_plain_character() -> None:
    text = code_text("const a = /unterminated\nconst b = 2 /* banned_token */\n", name="x.ts")
    assert "banned_token" not in text and "const b = 2" in text


def test_a_url_in_a_string_is_untouched_by_line_comment_handling() -> None:
    text = code_text("const u = 'http://x/y' /* banned_token */ // tail\nconst v = 1\n", name="x.ts")
    assert "http://x/y" in text and "banned_token" not in text and "const v = 1" in text


@pytest.mark.parametrize("name", ["x.mts", "x.cts"])
def test_module_typescript_suffixes_get_slash_and_block_comment_handling(name) -> None:
    source = "// banned_one\n/* banned_two */\nconst live = 1\n"
    text = code_text(source, name=name)
    assert "banned" not in text and "const live = 1" in text


@pytest.mark.parametrize(
    "source,kept",
    [
        ("const n = i++ / 2; /* banned_token */\n", "const n = i++ / 2;"),
        ("const n = i++ / 2 + '/'; /* banned_token */\n", "const n = i++ / 2 + '/';"),
        ("const n = i-- / 2 + '/'; /* banned_token */\n", "const n = i-- / 2 + '/';"),
        ("<b>x</b> '/' /* banned_token */\n", "<b>x</b> '/'"),
        ("const w = </b> /* banned_token */\n", "const w = </b>"),
        ("i++ / 2; // don't\n/* banned_token */\nconst k = 1\n", "i++ / 2;"),
        ("<div>x</div> // worker's\n/* banned_token */\nconst k = 1\n", "<div>x</div>"),
        ("x! / 2; // don't\n/* banned_token */\nconst k = 1\n", "x! / 2;"),
        ("const d = 8 / 2 / 1; /* banned_token */\n", "const d = 8 / 2 / 1;"),
        ("const n = x! / 2 + '/'; /* banned_token */\n", "const n = x! / 2 + '/';"),
        ("const of = 8;\nconst n = of / 2 + '/'; /* banned_token */\n", "const n = of / 2 + '/';"),
        ("<b>x</b> / 2 + '/'; /* banned_token */\n", "<b>x</b> / 2 + '/';"),
        ("const n = (a) / 2 + '/'; /* banned_token */\n", "const n = (a) / 2 + '/';"),
    ],
)
def test_a_division_is_never_read_as_a_regex_that_swallows_a_comment(source, kept) -> None:
    text = code_text(source, name="x.vue", strip_trailing=True)
    assert "banned_token" not in text and "worker" not in text and "don't" not in text, text
    assert kept in text, f"the code before the comment was damaged: {text!r}"


@pytest.mark.parametrize(
    "source,regex",
    [
        ("if (!/'/.test(x)) {} /* banned_token */\n", "!/'/.test(x)"),
        ("x = /'\\//; /* banned_token */\n", "/'\\//"),
        ("x = /a\\/\\/b/;  // banned_token\n", "/a\\/\\/b/;"),
        ("const re = /[//]/; /*\nbanned_token\n*/\n", "/[//]/;"),
        ("function f() { return /'/ } /* banned_token */\n", "return /'/"),
        ("const f = (s) => /'/.test(s); /* banned_token */\n", "=> /'/.test(s);"),
        ("if (a && !/'/.test(x)) {} /* banned_token */\n", "&& !/'/.test(x)"),
        ("if ((!/'/.test(x))) {} /* banned_token */\n", "(!/'/.test(x))"),
        ("if (!!/'/.test(x)) {} /* banned_token */\n", "!!/'/.test(x)"),
        ("function f() { return !/'/.test(x) } /* banned_token */\n", "return !/'/.test(x)"),
        ("!/'/.test(x); /* banned_token */\n", "!/'/.test(x);"),
    ],
)
def test_a_regex_literal_stays_a_regex_and_the_comment_after_it_is_stripped(source, regex) -> None:
    text = code_text(source, name="x.ts", strip_trailing=True)
    assert "banned_token" not in text, text
    assert regex in text, f"the regex literal was damaged: {text!r}"


def test_a_vue_line_with_a_closing_tag_a_html_comment_and_a_line_comment_is_read_as_code() -> None:
    text = code_text('<a href="/x/y">t</a> <!-- n --> // banned_token\n', name="x.vue", strip_trailing=True)
    assert 'href="/x/y">t</a>' in text and "banned_token" not in text and "<!-- n -->" in text


def test_a_vue_apostrophe_in_template_prose_does_not_hide_a_following_line_comment() -> None:
    """The template is markup (#21571): its apostrophe opens no string, so the script's `//` line is a comment."""
    source = "<template>\n<p>don't do this</p>\n</template>\n<script>\n// banned_token\nconst k = 1\n</script>\n"
    text = code_text(source, name="x.vue")
    assert "banned_token" not in text and "const k = 1" in text, text


#: A `/*` in a `.vue` template that is not a comment: prose, an attribute value, an HTML comment (#21571).
_TEMPLATE_SLASH_STAR = [
    "<p>Backed by /api/errors/* endpoints</p>",
    '<a href="/api/project/*">all</a>',
    "<!-- Backed by /api/errors/* -->",
]


@pytest.mark.parametrize("opener", _TEMPLATE_SLASH_STAR)
def test_a_slash_star_in_a_vue_template_opens_no_block_comment(opener) -> None:
    source = f'<!-- header -->\n<template>\n  {opener}\n  <div class="kept">x</div>\n</template>\n<script>\nconst a = 1\n</script>\n'
    text = code_text(source, name="x.vue")
    assert 'class="kept"' in text and "const a = 1" in text, text
    assert unterminated_construct(source, name="x.vue") is None


def test_a_block_comment_in_a_vue_script_or_style_is_still_stripped() -> None:
    source = "<template><p>t</p></template>\n<script>\n/* gone_a */ const a = 1\n</script>\n<style>\n/* gone_b */ .x {}\n</style>\n"
    text = code_text(source, name="x.vue")
    assert "gone_a" not in text and "gone_b" not in text and "const a = 1" in text and ".x {}" in text, text


def test_a_block_comment_header_above_a_vue_component_is_still_stripped() -> None:
    """A `/** */` licence header outside every block is a comment, not markup (#21571)."""
    source = "/**\n * gone_header: Issue #7453\n */\n<template>\n  <p>kept</p>\n</template>\n"
    text = code_text(source, name="x.vue")
    assert "gone_header" not in text and "<p>kept</p>" in text, text


def test_a_compact_one_line_root_template_is_markup_too() -> None:
    """`<template>...</template>` on one line has a `/api/errors/*` in it: no block comment, the rest stays (#21571)."""
    source = "<template><p>Backed by /api/errors/*</p></template>\n<script>\nconst a = 1 // gone\n</script>\n"
    text = code_text(source, name="x.vue", strip_trailing=True)
    assert "/api/errors/*" in text and "const a = 1" in text and "gone" not in text, text
    assert unterminated_construct(source, name="x.vue") is None


def test_a_root_template_with_an_indented_close_and_a_nested_slot_is_one_markup_span() -> None:
    """The root closes at its LAST `</template>` before the script, indented or not; a slot's close is not it (#21571)."""
    source = (
        "<template>\n  <Foo>\n    <template #x>/api/a/*</template>\n  </Foo>\n  <p>/api/b/*</p>\n  </template>\n"
        "<script>\n/* gone */ const a = 1\n</script>\n"
    )
    text = code_text(source, name="x.vue")
    assert "/api/a/*" in text and "/api/b/*" in text and "const a = 1" in text and "gone" not in text, text
    assert unterminated_construct(source, name="x.vue") is None


def test_template_tags_inside_a_script_literal_are_script_text() -> None:
    """A line-start `<template>` in a backtick literal in script is not the root template (#21571)."""
    source = "<script>\nconst html = `\n<template>\n<p>x</p>\n</template>\n` /* gone */\n</script>\n"
    text = code_text(source, name="x.vue")
    assert "gone" not in text and "<p>x</p>" in text, text
    assert unterminated_construct(source, name="x.vue") is None


def test_html_comments_in_a_vue_template_are_left_for_the_explicit_stripper() -> None:
    """The recorded choice (#21571): `code_lines` keeps `<!-- -->`; `strip_html_comments` is the call that removes it."""
    source = "<template>\n<!-- kept_note -->\n<p>x</p>\n</template>\n"
    assert "kept_note" in code_text(source, name="x.vue")
    assert "kept_note" not in strip_html_comments(source)


def test_a_script_runner_tag_is_not_a_script_block() -> None:
    """`<script-runner>` is a component; `\\b` matches `-` and it opened a block a later `</script>` closed (#21797)."""
    source = '<template>\n<script-runner />\n<p class="kept">x</p>\n</template>\n<script>\n/* gone */ const a = 1\n</script>\n'
    text = code_text(source, name="x.vue")
    assert 'class="kept"' in text and "gone" not in text, text
    assert re.search(SCRIPT_ELEMENT, source, SCRIPT_ELEMENT_FLAGS).group(1).strip() == "/* gone */ const a = 1"


@pytest.mark.parametrize(
    ("source", "name", "ended"),
    [
        ("const a = 1 /* never closed\nconst b = 2\n", "x.ts", "block comment"),
        ("const a = `never closed\nconst b = 2\n", "x.ts", "quote"),
        ("<script>\n/* never closed\n</script>\n", "x.vue", "block comment"),
        ("const a = 'closed' /* ok */\n", "x.ts", None),
        ("const a = 'it\\'s'\nconst b = \"x\"\n", "x.js", None),
        ("# no block comments here /* \n", "x.py", None),
    ],
)
def test_the_scan_reports_a_file_that_ends_inside_a_comment_or_a_quote(source, name, ended) -> None:
    """Reached the end of the file inside a construct is surfaced, not silently blanked (#21571)."""
    assert unterminated_construct(source, name=name) == ended


def test_a_crlf_line_continuation_in_a_quoted_string_is_one_escape() -> None:
    """`\\` + CRLF continues a single-quoted string; the `\\r` must not eat the escape and let `\\n` end the quote (#21571)."""
    source = "const a = 'one \\\r\ntwo' /* gone */\r\nconst b = 1\r\n"
    text = code_text(source, name="x.ts")
    assert "gone" not in text and "const b = 1" in text, text
    assert "one" in text and "two'" in text, text
    assert unterminated_construct(source, name="x.ts") is None


def test_an_apostrophe_in_prose_does_not_run_a_string_past_the_line() -> None:
    """A single or double quote ends at a newline; only a template literal spans lines (#21571)."""
    text = code_text("const a = don't\nconst keep = 1\n", name="x.ts")
    assert "const keep = 1" in text and unterminated_construct("const a = don't\n", name="x.ts") is None


#: Lines where the scanner and the older quote-only trailing strip must cut at the same place.
_AGREED = [
    ("const a = 1 // c", "const a = 1 "),
    ("const u = 'http://x/y' // c", "const u = 'http://x/y' "),
    ('const s = "a // b" // c', 'const s = "a // b" '),
    ("no comment here", "no comment here"),
    ("const n = i++ / 2; // c", "const n = i++ / 2; "),
    ("x! / 2; // c", "x! / 2; "),
    ("<b>x</b> // c", "<b>x</b> "),
]

#: Lines the quote-only strip cannot read (a regex class, an escaped slash, a template, a division).
_SCANNER_ONLY = [
    ("const re = /[//]/; // c", "const re = /[//]/; "),
    ("x = /a\\/\\/b/; // c", "x = /a\\/\\/b/; "),
    ("const t = `x // y` // c", "const t = `x // y` "),
]


@pytest.mark.parametrize("line,expected", _AGREED)
def test_the_trailing_cut_is_the_scanners_and_matches_the_quote_only_strip_where_that_can_read_the_line(
    line, expected
) -> None:
    assert code_text(line + "\n", name="x.ts", strip_trailing=True) == expected
    assert strip_trailing_comment(line, ("//",)) == expected, "the two stages disagree on a line both can read"


@pytest.mark.parametrize("line,expected", _SCANNER_ONLY)
def test_the_trailing_cut_follows_the_scanner_on_lines_the_quote_only_strip_cannot_read(line, expected) -> None:
    assert code_text(line + "\n", name="x.ts", strip_trailing=True) == expected


def test_a_line_that_is_only_a_comment_is_dropped_and_numbering_survives_the_scanner_cut() -> None:
    lines = code_lines("// whole\nconst a = 1 // t\n/* b */ const b = /[//]/ // t\n", name="x.ts", strip_trailing=True)
    assert [(line.lineno, line.text.strip()) for line in lines] == [(2, "const a = 1"), (3, "const b = /[//]/")]


def test_a_template_literal_line_starting_with_double_slash_is_code_and_a_real_comment_line_is_not() -> None:
    """#21883: the whole-line drop follows the scanner, so a line inside a template literal is kept."""
    source = "const text = `\n// ${api.get<Shape>('/x')}\n`;\n// api.get<Real>('/y')\nconst z = 1;\n"
    lines = code_lines(source, name="x.ts")
    assert [line.lineno for line in lines] == [1, 2, 3, 5]
    assert "api.get<Shape>" in code_text(source, name="x.ts")
    assert "api.get<Real>" not in code_text(source, name="x.ts")


def test_a_string_continuation_line_and_an_indented_comment_follow_the_scanner_too() -> None:
    source = "const a = `\n    // kept\n`;\n    // dropped\n/* b */ // dropped too\nconst c = 2;\n"
    assert [line.lineno for line in code_lines(source, name="x.vue")] == [1, 2, 3, 6]


@pytest.mark.parametrize(
    ("source", "gone", "kept"),
    [
        ("a {# gone_one #} b\n", "gone_one", "a"),
        ("keep_top\n{#\n gone_many\n more\n#}\nkeep_bottom\n", "gone_many", "keep_bottom"),
        ("{#- gone_trim -#}\nkeep_me\n", "gone_trim", "keep_me"),
        ('x = {{ "{# kept_str" }} {# gone_after #}\n', "gone_after", "{# kept_str"),
        ("{% set a = '{# kept_tag' %} {# gone_after #}\n", "gone_after", "{# kept_tag"),
    ],
)
def test_a_jinja_comment_is_stripped_and_a_quoted_opener_in_an_expression_is_data(source, gone, kept) -> None:
    """#22099: `{# #}` (single- and multi-line) in a `.j2` goes; a `{#` inside a quoted Jinja string is data."""
    text = code_text(source, name="x.conf.j2")
    assert gone not in text, text
    assert kept in text, text


def test_the_same_literal_outside_a_jinja_comment_is_kept_and_line_numbers_hold() -> None:
    source = "{# secret_flag #}\nsecret_flag on;\n{#\nsecret_flag\n#}\nlast\n"
    lines = code_lines(source, name="nginx.conf.j2")
    assert [line.lineno for line in lines if "secret_flag" in line.text] == [2]
    assert [line.lineno for line in lines if "last" in line.text] == [6]


def test_a_single_line_jinja_comment_leaves_no_stray_brace_and_the_host_marker_still_works() -> None:
    source = "listen 80; {# why #}\n# host comment\nroot /x; # trailing\n"
    text = code_text(source, name="a.conf.j2", strip_trailing=True)
    assert "{" not in text and "why" not in text and "host comment" not in text and "trailing" not in text, text
    assert "listen 80;" in text and "root /x;" in text


def test_the_html_comment_helpers_are_built_on_the_one_shared_pattern() -> None:
    """#21569 AC3: `<!--` is the shared helper's, defined once in `autobot_shared.html_comments` (#22261)."""
    from autobot_shared.html_comments import HTML_COMMENT_PATTERN
    from tools.lint import _comment_syntax as cs

    assert HTML_COMMENT_PATTERN in cs._HTML_SCRIPT_OR_COMMENT.pattern
    assert strip_html_comments("a<!-- x\ny -->b") == "a\nb"


@pytest.mark.parametrize(
    "source",
    [
        '<template><input placeholder="/logs/*"><div class="X"></div></template><style>/* x */</style>',
        "<script setup>const g = import.meta.glob('./*.vue'); const c = 'X'; /* x */</script>",
    ],
)
def test_a_slash_star_in_a_string_or_attribute_blanks_nothing_in_the_html_and_block_pass(source: str) -> None:
    """#22557: the one-pass stripper reads strings through the shared lexer, so `/*` in a string is data."""
    text = strip_html_and_block_comments(source)
    assert "X" in text and "/* x */" not in text and len(text) == len(source), text


def test_a_backtick_in_a_script_line_comment_hides_no_later_block_comment() -> None:
    """#22557: a `<script>` body is JS, so `//` starts a comment there and its odd backtick opens no template."""
    source = "<script>\n// odd ` tick\nconst k = 'X'; /* gone */\n</script><style>a { b: url(//c); } /* gone */</style>"
    text = strip_html_and_block_comments(source)
    assert "X" in text and "gone" not in text and len(text) == len(source), text


def test_the_html_and_block_pass_still_lets_the_first_opener_win() -> None:
    text = strip_html_and_block_comments("/* <!-- */ live /* --> */ a<!-- gone -->b")
    assert "live" in text and "gone" not in text and text.endswith("ab"), text


@pytest.mark.parametrize("source", ["Don't <!-- gone --> it's", "a `b\n<!-- gone -->\nc` d", "it's /* gone */ x's"])
def test_a_quote_in_plain_markup_text_is_not_a_string_in_the_html_and_block_pass(source: str) -> None:
    """#22557: only a tag or a script/style body reads quotes as strings; an apostrophe or backtick in prose is text."""
    assert "gone" not in strip_html_and_block_comments(source)


def test_a_double_slash_in_a_vue_style_is_css_data_and_a_script_comment_is_still_cut() -> None:
    """#22557: CSS has no `//` comment, so `url(//cdn/x)` must not hide the `@apply` after it."""
    source = "<template><p>t</p></template>\n<style>\n.a { background: url(//cdn/x); @apply X; }\n</style>\n"
    assert "@apply X;" in code_text(source, name="x.vue")
    script = "<template><p>t</p></template>\n<script>\nconst a = 1 // cut_me\n</script>\n"
    assert "cut_me" not in code_text(script, name="x.vue", strip_trailing=True)
