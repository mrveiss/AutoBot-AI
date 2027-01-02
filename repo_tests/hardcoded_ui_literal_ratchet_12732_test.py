# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
r"""No new hard-coded English UI text in a `.vue` file (#12732).

The boundary, the kinds of literal and the shrink rule are in
`repo_tests/_hardcoded_ui_literal_baseline.py`; the detector is
`repo_tests/_ui_literal_scan.py` (shared with the SLM guard #15665) and the
enumeration `repo_tests/_hardcoded_ui_literal_detect.py`.

**Second derivation (template-text and attribute).** The detector lists the
tracked files and reads the template with `html.parser`. `_ui_literal_rederive.py`
enumerates with `git ls-files` and matches with regexes; the two are compared as
SETS of (file, kind, literal). They are not equal and are not expected to be:
the regexes are the narrower prototype. Every difference must be explained by a
named, enumerated exclusion (listed in `_ui_literal_rederive.py`), and the test
fails on any difference that none explains. Differences found while freezing:
a greedy template match that began inside a `<script>` JSDoc mention of
`<template>` (detector fix: script and style blocks are blanked first), the
#15665 identifier rule, which hid every plain one-word label (narrowed for both
guards: a plain word is prose), and attributes skipped on or inside `<pre>`/`<code>` (detector fix: only
the content of an opaque element is opaque).

**The script and interpolation kinds stay un-re-derived, stated rather than left ambiguous.**
Both match JavaScript string literals by their place in an expression; the only
independent method would be a JavaScript parser, which this suite does not
carry, and a hand-rolled one would share the matcher's blind spots. They are covered
by known positives and by synthetic fixtures instead.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import pytest
from repo_tests._hardcoded_ui_literal_baseline import (
    HARDCODED_UI_LITERAL_IDS,
    HARDCODED_UI_LITERALS,
    literal_digest,
)
from repo_tests._hardcoded_ui_literal_detect import (
    APP_TREES,
    REACH_UI_LITERAL_FILES,
    formatter_files,
    literals_in,
    scan,
    scanned_files,
)
from repo_tests._paths import repo_root
from repo_tests._ui_literal_interpolation import shown_literals
from repo_tests._ui_literal_rederive import (
    explain_parser_only,
    explain_regex_only,
    rederived,
    regex_literals,
    tracked_vue_files,
)
from repo_tests._ui_literal_scan import literals_in_source, script_literals, template_hits, ts_literals

from autobot_shared.isolated_git import make_repo

_PANEL = "autobot-frontend/src/components/knowledge/connectors/ConnectorHistoryPanel.vue"
# The panel's own literals are in the locale files since #24337, so the known positive is kept here,
# in the shape the panel had them.
_PANEL_SHAPE = """<template>
  <div class="history-panel">
    <h3 class="panel-title">Sync History</h3>
    <button class="close-btn" aria-label="Close" @click="emit('close')">✕</button>
    <BaseBadge variant="warning" size="xs">Running</BaseBadge>
    <div v-else-if="history.length === 0" class="empty-state">No sync history yet.</div>
  </div>
</template>
"""
_PANEL_LITERALS = {
    ("template-text", "Sync History"),
    ("template-text", "Running"),
    ("template-text", "No sync history yet."),
    ("attribute", "Close"),
}
_FIX = (
    "Use t('...') with an English key in en.json, e.g. `label: t('area.thing.label')` for a "
    "script `label:` or `zeroText:` literal (#19885); English-only i18n, SLM locales go "
    "through scripts/lift_locale_translations.py. The untranslated ratchet may rise by "
    "exactly the moved keys (owner ruling, #12732)."
)


@pytest.fixture(scope="module")
def measured() -> dict[str, list[tuple[str, str]]]:
    return scan(repo_root())


def identity_diff(recorded, measured):
    """Per-file multiset diff of recorded digests against measured (kind, literal) pairs.

    Returns (new, stale): new is {file: [(kind, literal)]} with the CURRENT text from the scan,
    stale is {file: [digest]}. The baseline holds digests only (#18802), so a stale entry is
    named by its digest.
    """
    new, stale = {}, {}
    for f in sorted(set(recorded) | set(measured)):
        pairs = measured.get(f, [])
        have, had = Counter(literal_digest(k, t) for k, t in pairs), Counter(recorded.get(f, []))
        added = have - had
        if added:
            text = {literal_digest(k, t): (k, t) for k, t in pairs}
            new[f] = sorted(text[d] for d in added.elements())
        if gone := sorted((had - have).elements()):
            stale[f] = gone
    return new, stale


class TestThePopulationOnlyShrinks:
    def test_no_file_gains_a_literal(self, measured):
        new, _ = identity_diff(HARDCODED_UI_LITERAL_IDS, measured)
        assert not new, f"hard-coded UI text not in the baseline (file: [(kind, literal)]) {new}. {_FIX}"

    def test_a_removed_literal_is_deleted_in_the_commit_that_did_the_work(self, measured):
        _, stale = identity_diff(HARDCODED_UI_LITERAL_IDS, measured)
        assert not stale, (
            "literals gone from these files; delete these digests from "
            f"hardcoded_ui_literal_baseline_12732.json: {stale}"
        )

    def test_a_swap_in_one_file_fails_both_ways(self):
        """A per-file count passed this (#18802): one literal out, another in, same total."""
        recorded = {"A.vue": [literal_digest("script", "Old text")]}
        new, stale = identity_diff(recorded, {"A.vue": [("script", "New text")]})
        assert new == {"A.vue": [("script", "New text")]}
        assert stale == {"A.vue": [literal_digest("script", "Old text")]}
        assert identity_diff(recorded, {"A.vue": [("script", "Old text")]}) == ({}, {})

    def test_a_duplicate_literal_counts_twice(self):
        recorded = {"A.vue": [literal_digest("attribute", "Close")]}
        new, _ = identity_diff(recorded, {"A.vue": [("attribute", "Close")] * 2})
        assert new == {"A.vue": [("attribute", "Close")]}

    def test_the_kind_is_part_of_the_identity(self):
        """The same text as a different kind is a different literal."""
        assert literal_digest("attribute", "Close") != literal_digest("template-text", "Close")

    def test_the_baseline_stores_no_literal_text(self):
        """Digests only: no secret-shaped placeholder text in a tracked file (#18802)."""
        digest = re.compile(r"^[0-9a-f]{8}$")
        bad = {f: d for f, v in HARDCODED_UI_LITERAL_IDS.items() for d in v if not digest.match(d)}
        assert not bad, f"baseline entries that are not 8-hex digests: {bad}"

    def test_a_file_that_reaches_zero_leaves_the_dict(self, measured):
        gone = sorted(f for f in HARDCODED_UI_LITERALS if f not in measured)
        assert not gone, f"now at 0 literals (or deleted); remove from the baseline: {gone}"

    def test_the_baseline_has_no_zero_or_foreign_entries(self):
        files = set(scanned_files(repo_root()))
        bad = [f for f, n in HARDCODED_UI_LITERALS.items() if n <= 0 or f not in files]
        assert not bad, f"entries that are zero or outside the boundary: {bad}"

    def test_the_baseline_is_sorted(self):
        keys = list(HARDCODED_UI_LITERAL_IDS)
        assert keys == sorted(keys)
        unsorted = [f for f, v in HARDCODED_UI_LITERAL_IDS.items() if v != sorted(v)]
        assert not unsorted, f"digests not sorted within: {unsorted}"


class TestTheBoundaryDoesNotMoveSilently:
    def test_the_sweep_reaches_the_tree(self):
        read = len(scanned_files(repo_root()))
        assert read >= REACH_UI_LITERAL_FILES.floor, f"opened only {read} files, floor {REACH_UI_LITERAL_FILES.floor}"

    def test_both_apps_are_enumerated(self):
        files = scanned_files(repo_root())
        for tree in APP_TREES:
            assert any(f.startswith(tree.as_posix() + "/") for f in files), tree

    def test_a_known_component_is_in_and_non_product_files_are_out(self):
        files = scanned_files(repo_root())
        assert _PANEL in files
        tracked = tracked_vue_files(repo_root())
        assert not [f for f in files if "__tests__/" in f or ".stories." in f or ".spec." in f]
        excluded = [f for f in tracked if f not in files]
        assert all("__tests__/" in f or ".stories." in f or ".spec." in f or ".test." in f for f in excluded)

    def test_each_app_has_pinned_literals(self):
        for tree in APP_TREES:
            assert any(f.startswith(tree.as_posix() + "/") for f in HARDCODED_UI_LITERALS), tree


class TestKnownPositive:
    def test_the_detector_finds_the_history_panel_literals(self):
        assert _PANEL_LITERALS <= set(literals_in(_PANEL_SHAPE))


class TestLabelAndZeroTextFields:
    """`label:` and `zeroText:` in `<script>` (#19885): a positive, a negative and a growth control each."""

    def _script(self, body: str) -> list[str]:
        return [t for k, t in literals_in(f"<script>{body}</script>") if k == "script"]

    def test_label_positive(self):
        assert self._script("const o = [{ value: 'a', label: 'Total Nodes' }]") == ["Total Nodes"]

    def test_zero_text_positive(self):
        assert self._script("const f = { zeroText: 'No data yet' }") == ["No data yet"]

    def test_label_negatives(self):
        body = "[{ label: t('x.y') }, { label: name }, { label: 'lower case' }, { label: 'PDF' }, { label: 'Chat' }]"
        assert self._script(body) == []

    def test_zero_text_negatives(self):
        assert self._script("{ zeroText: t('common.zeroSize') }, { zeroText: size }, { nullText: '—' }") == []

    @pytest.mark.parametrize(
        ("body", "found"),
        [
            ("{ zeroText: '0B' }", "0B"),
            ("{ nullText: '0 B' }", "0 B"),
            ("{ label: '1.5 KB' }", "1.5 KB"),
            ("{ label: '2 GiB' }", "2 GiB"),
            ("[{ label: 'SLOs' }]", "SLOs"),
        ],
    )
    def test_the_size_and_acronym_plural_shapes_are_seen(self, body, found):
        """The #19885 sites: a size or an acronym plural is visible text the prose rule cannot see."""
        assert self._script(body) == [found]

    @pytest.mark.parametrize("value", ["1h", "6h", "24h", "7d", "30 min", "500ms"])
    def test_a_time_unit_after_label_is_seen(self, value):
        """The #20765 sites: `label: '24h'` is visible text; the shape is limited to `label:`."""
        assert self._script(f"[{{ value: '1', label: '{value}' }}]") == [value]

    @pytest.mark.parametrize("body", ["{ 'label': '24h' }", '{ "label": "24h" }', "{ label : '24h' }"])
    def test_a_quoted_or_spaced_label_key_is_seen(self, body):
        assert self._script(body) == ["24h"]

    def test_a_fractional_time_value_is_seen(self):
        assert self._script("[{ label: '1.5h' }, { label: '0.5 d' }]") == ["1.5h", "0.5 d"]

    def test_a_longer_key_ending_in_label_is_not_the_label_key(self):
        assert self._script("{ sublabel: '24h', 'ariaLabel': '7d' }") == []

    def test_the_ts_formatter_scan_reaches_the_time_label(self):
        """`ts_literals` shares the matcher (#20765): a label is seen, a time-like `value` is not."""
        found = ts_literals("export const R = [{ label: '24h', value: '24h' }, { id: '7d' }]")
        assert found == [("script", "24h")]

    def test_a_time_unit_under_another_key_stays_unmatched(self):
        """`'3d'` as a mode id (`m.value = '3d'`, `viewMode === '3d'`) is not text; neither is `{ value: '24h' }`."""
        assert self._script("m.value = '3d'; if (viewMode === '3d') {}; const o = { value: '24h', id: '7d' }") == []

    def test_other_short_shapes_stay_unmatched(self):
        """A bare acronym, a short word, a lone unit and a unit-less number after `label:` are not these shapes."""
        assert (
            self._script("[{ label: 'PDF' }, { label: 'Chat' }, { label: 's' }, { label: '24' }, { label: '2x' }]")
            == []
        )

    def test_a_label_key_outside_script_is_not_a_script_literal(self):
        src = "<template><p>{ label: 'Hello there' }</p></template>"
        assert [t for k, t in literals_in(src) if k == "script"] == []

    @pytest.mark.parametrize("key", ["label", "zeroText", "nullText"])
    def test_the_frozen_baseline_fails_on_a_new_literal(self, measured, key):
        """Real recorded digests for a real baselined file plus one new literal: the diff names it."""
        rel = next(f for f in sorted(measured) if any(k == "script" for k, _ in measured[f]))
        added = ("script", "Brand new words")
        source = (
            (repo_root() / rel)
            .read_text(encoding="utf-8")
            .replace("<script", f"<script>const _n = {{ {key}: 'Brand new words' }}</script>\n<script", 1)
        )
        assert added in literals_in(source)
        new, stale = identity_diff({rel: HARDCODED_UI_LITERAL_IDS[rel]}, {rel: literals_in(source)})
        assert new == {rel: [added]} and stale == {}

    @pytest.mark.parametrize("key", ["label", "zeroText"])
    def test_a_duplicate_new_literal_counts_twice(self, key):
        body = f"{{ {key}: 'Same words' }}, {{ {key}: 'Same words' }}"
        pairs = [("script", t) for t in self._script(body)]
        recorded = {"A.vue": [literal_digest("script", "Same words")]}
        assert identity_diff(recorded, {"A.vue": pairs})[0] == {"A.vue": [("script", "Same words")]}

    def test_the_formatter_modules_are_scanned(self):
        """The `.ts` formatter that held `nullText: '0 B'` (#19885) is in the scanned set."""
        assert "autobot-frontend/src/utils/formatHelpers.ts" in formatter_files(repo_root())

    def test_a_planted_size_text_in_a_formatter_is_found(self, tmp_path):
        """A `.ts` formatter planted with the pre-#19885 shape: `scan` reports it as a script literal."""
        make_repo(tmp_path)
        mod = tmp_path / APP_TREES[0] / "utils" / "formatPlanted.ts"
        mod.parent.mkdir(parents=True)
        mod.write_text("export const opts = { nullText: '0 B', zeroText: t('x') }\n", encoding="utf-8")
        assert scan(tmp_path) == {f"{APP_TREES[0].as_posix()}/utils/formatPlanted.ts": [("script", "0 B")]}

    def test_the_known_positive_in_a_real_component(self):
        text = (repo_root() / "autobot-slm-frontend/src/components/fleet/FleetSummary.vue").read_text(encoding="utf-8")
        assert ("script", "Total Nodes") in literals_in(text)


class TestEachMatcherOnSyntheticSources:
    def _kinds(self, source: str, kind: str) -> list[str]:
        return [t for k, t in literals_in(source) if k == kind]

    def test_template_text_is_found(self):
        assert self._kinds("<template><p>Hello world</p></template>", "template-text") == ["Hello world"]

    def test_template_text_negatives(self):
        src = "<template><p>{{ t('x') }}</p><i>OK</i><b>ab</b><u>HELP</u>" "<!-- <s>Hidden words</s> --></template>"
        assert self._kinds(src, "template-text") == []

    def test_a_template_tag_in_a_script_comment_does_not_open_the_template(self):
        src = "<script>\n/* <template #x> <b>Edit</b> */\n</script>\n<template><p>Real text</p></template>"
        assert self._kinds(src, "template-text") == ["Real text"]

    def test_text_outside_the_template_is_ignored(self):
        assert self._kinds("<script>const a = '<p>Hello there</p>'</script>", "template-text") == []

    def test_unbound_attribute_is_found(self):
        src = '<template><input placeholder="Search here" aria-label="Go"></template>'
        assert self._kinds(src, "attribute") == ["Search here"]

    def test_aria_description_is_found(self):
        assert self._kinds('<template><i aria-description="Opens the menu"></i></template>', "attribute") == [
            "Opens the menu"
        ]

    def test_attribute_negatives(self):
        src = (
            '<template><a :title="x" @title="y" data-title="Some words" '
            'title="{{ a }}" label="x"></a><!-- <i alt="Hidden words"> --></template>'
        )
        assert self._kinds(src, "attribute") == []

    def test_script_literal_is_found(self):
        src = "<script>msg.value = 'Failed to load'; throw new Error(\"Bad request\")</script>"
        assert self._kinds(src, "script") == ["Failed to load", "Bad request"]

    def test_script_negatives(self):
        src = "<script>a.value = 'lower case'; b.value = t('x'); title: 'A'</script>"
        assert self._kinds(src, "script") == []

    def test_script_quotes_close_on_the_opening_delimiter(self):
        """An apostrophe inside double quotes, and double quotes inside single (#18802)."""
        src = "<script>alert(\"Can't connect\"); e.value = 'Say \"hi\" now'; title: `It's ${n}`</script>"
        assert self._kinds(src, "script") == ["Can't connect", 'Say "hi" now', "It's ${n}"]

    def test_script_literal_with_an_escaped_quote_is_recorded(self):
        """`label: 'Let\\'s go'` is a literal; an escaped quote does not end it or hide it."""
        src = '<script>const o = { label: \'Let\\\'s go\', zeroText: "Say \\"hi\\" now" }</script>'
        assert self._kinds(src, "script") == ["Let\\'s go", 'Say \\"hi\\" now']

    def test_script_quote_negatives(self):
        """A mismatched pair is not a literal, nor is a lower-case string with an apostrophe."""
        assert self._kinds("<script>alert(\"Unclosed text')</script>", "script") == []
        assert self._kinds('<script>x.value = "don\'t count"</script>', "script") == []

    @pytest.mark.parametrize(
        "comment",
        ["// label: 'Total Nodes'", "/* label: '1h', nullText: '0 B' */", "/**\n * message: 'Not shown'\n */"],
    )
    def test_a_literal_in_a_comment_is_not_shown(self, comment):
        """#21038: in a component and in a formatter module, before and after real text."""
        body = f"{comment}\nconst o = {{ title: 'Real words' }} {comment}\n"
        assert self._kinds(f"<script>{body}</script>", "script") == ["Real words"]
        assert ts_literals(body) == [("script", "Real words")]

    @pytest.mark.parametrize("text", ["See https://example.test/docs", "Both // and /* stay */ here"])
    def test_a_string_with_a_comment_opener_stays_whole(self, text):
        body = f"const o = {{ message: '{text}', url: 'https://example.test' }} // label: 'Total Nodes'\n"
        assert self._kinds(f"<script>{body}</script>", "script") == [text]
        assert ts_literals(body) == [("script", text)]

    def test_script_text_in_template_is_not_a_script_literal(self):
        assert self._kinds("<template><p>message: 'Hello there'</p></template>", "script") == []


class TestInterpolatedLiterals:
    """A string literal that `{{ }}` puts on the screen (#17688)."""

    def _shown(self, body: str) -> list[str]:
        return [t for k, t in literals_in(f"<template><p>{body}</p></template>") if k == "interpolation"]

    def test_the_transcriber_push_button_is_caught(self):
        """The shape #17535 fixed by hand: putting it back is a finding in both guards."""
        source = "<template>\n<button>\n  {{ pushing ? 'Pushing…' : 'Confirm' }}\n</button>\n</template>"
        assert literals_in(source) == [("interpolation", "Pushing…"), ("interpolation", "Confirm")]
        assert literals_in_source(source, "KbPushButton.vue") == [
            "KbPushButton.vue:3 Pushing…",
            "KbPushButton.vue:3 Confirm",
        ]
        fixed = "<template><button>{{ $t(pushing ? 'transcriber.kb.pushing' : 'common.confirm') }}</button></template>"
        assert literals_in(fixed) == []

    @pytest.mark.parametrize(
        ("body", "found"),
        [
            ("{{ name || 'Unknown' }}", ["Unknown"]),
            ("{{ name ?? 'Unknown' }}", ["Unknown"]),
            ("{{ saved && 'Saved now' }}", ["Saved now"]),
            ("{{ 'Edited by ' + name }}", ["Edited by"]),
            ("{{ name + ' was here' }}", ["was here"]),
            ("{{ 'Whole text' }}", ["Whole text"]),
            ("{{ (busy ? 'Saving' : 'Saved') }}", ["Saving", "Saved"]),
            ("{{ a ? b ? 'First one' : 'Second one' : 'Third one' }}", ["First one", "Second one", "Third one"]),
            ("{{ 1 < n ? 'Many items' : 'One item' }}", ["Many items", "One item"]),
            ("{{ `Edit role: ${name}` }}", ["Edit role: ${name}"]),
            ("{{ `Retry${n > 0 ? ` (${n} times)` : ''}` }}", ["Retry${n > 0 ? ` (${n} times)` : ''}", "(${n} times)"]),
            ("{{ $t('a.b', { name: user || 'Nobody' }) }}", ["Nobody"]),
            ("{{ names.map((n) => 'Some name') }}", ["Some name"]),
            ("{{ `${n} files.` }}", ["${n} files."]),
            ("{{ f(x, { style: wide ? 'Long form' : 'Short form' }) }}", ["Long form", "Short form"]),
            ('{{ ok ? "It\'s done" : x }}', ["It's done"]),
        ],
    )
    def test_what_the_expression_can_evaluate_to_is_seen(self, body, found):
        assert self._shown(body) == found

    @pytest.mark.parametrize(
        "body",
        [
            "{{ $t('Some words') }}",
            "{{ $t(busy ? 'area.saving' : 'area.save') }}",
            "{{ $t('status.' + state) }}",
            "{{ $t(base + '.title') }}",
            "{{ formatDuration(s, { style: 'clock', rounding: 'floor' }) }}",
            "{{ mode === 'Some words' ? a : b }}",
            "{{ 'Some words' === mode ? a : b }}",
            "{{ labels['Some words'] }}",
            "{{ value || '—' }}",
            "{{ ok ? 'Yes' : 'No' }}",
            "{{ `${used}/${total}` }}",
            "{{ kind || 'node_id' }}",
        ],
    )
    def test_a_key_an_option_a_comparison_and_a_short_text_are_not(self, body):
        assert self._shown(body) == []

    def test_a_less_than_sign_does_not_turn_the_expression_into_text(self):
        """The parser hands `a < b` over in pieces; read apart, the second piece looks like a text node."""
        assert literals_in("<template><p>{{ 1 < n ? 'Many items' : '' }}</p></template>") == [
            ("interpolation", "Many items")
        ]

    def test_opaque_elements_and_comments_are_not_read(self):
        assert self._shown("<code>{{ lang || 'Plain text' }}</code><!-- {{ a || 'Hidden words' }} -->") == []

    def test_the_colon_of_an_object_inside_a_branch_does_not_end_the_branch(self):
        expression = "open ? f({ k: 'Not shown' }) : 'Shown text'"
        assert [hit.text for hit in shown_literals(expression)] == ["Shown text"]

    def test_the_text_around_a_hole_decides_whether_a_template_literal_is_prose(self):
        [hit] = shown_literals("`${count} items of ${total}`")
        assert (hit.text, hit.prose.split()) == ("${count} items of ${total}", ["items", "of"])

    def test_the_kind_starts_at_zero(self, measured):
        """The 58 sites found when the kind was added were moved to `t()`, not recorded."""
        assert not [(f, t) for f, pairs in measured.items() for k, t in pairs if k == "interpolation"]


# ---- second derivation -------------------------------------------------------


def _detected(root: Path) -> set[tuple[str, str, str]]:
    rederived_kinds = {"template-text", "attribute"}
    return {(rel, kind, text) for rel, found in scan(root).items() for kind, text in found if kind in rederived_kinds}


def _unexplained(root: Path) -> list[tuple[str, str, str, str]]:
    """Differences between the two derivations that no named exclusion explains."""
    detected, other = _detected(root), rederived(root)
    out = []
    for side, items, explain in (
        ("regex-only", other - detected, explain_regex_only),
        ("parser-only", detected - other, explain_parser_only),
    ):
        for rel, kind, text in sorted(items):
            source = (root / rel).read_text(encoding="utf-8", errors="replace")
            if explain(source, kind, text) is None:
                out.append((side, rel, kind, text))
    return out


class TestSecondDerivation:
    def test_the_rederivation_finds_its_own_known_positive(self):
        found = regex_literals(_PANEL_SHAPE)
        assert _PANEL_LITERALS <= found

    def test_the_regexes_apply_the_predicate_on_synthetic_input(self):
        src = (
            '<template><p>Hello world</p><i>OK</i><b>{{ t("x") }}</b>'
            '<!-- <s>Hidden words</s> --><a :title="x" title="Real words"></a></template>'
        )
        assert regex_literals(src) == {("template-text", "Hello world"), ("attribute", "Real words")}

    def test_enumerations_agree(self):
        assert set(tracked_vue_files(repo_root())) == set(scanned_files(repo_root()))

    def test_both_derivations_find_a_large_shared_core(self):
        detected, other = _detected(repo_root()), rederived(repo_root())
        assert len(detected & other) >= 0.5 * len(other), "the derivations no longer describe the same population"

    def test_every_difference_has_a_named_justification(self):
        assert not _unexplained(repo_root()), f"unexplained differences: {_unexplained(repo_root())[:10]}"

    def test_the_exclusion_rules_explain_synthetic_differences(self):
        src = "<template><code>autobot-backend</code><p>By {{ x }} here</p></template>"
        assert explain_regex_only(src, "template-text", "some directory") is None
        assert explain_regex_only(src, "template-text", "autobot-backend") == "opaque-element"
        assert explain_parser_only(src, "template-text", "By   here") == "beside-interpolation"
        assert explain_parser_only(src, "template-text", "Nothing explains this") is None

    def test_an_exclusion_is_positional_and_requires_the_rest_to_match(self):
        src = "<template><p>Same name</p><code>Same name</code></template>"
        assert explain_regex_only(src, "template-text", "Same name") is None
        assert explain_parser_only(src, "template-text", "3 items found") == "outside-regex-class"
        assert explain_parser_only(src, "template-text", "Plain words here") is None
        assert explain_parser_only(src, "attribute", "*.pdf, *.md") == "outside-regex-class"


def test_script_blocks_end_at_any_valid_closing_tag() -> None:
    """`</script >` and `</SCRIPT foo>` close a block too (CodeQL py/bad-tag-filter, #12732)."""
    source = (
        "<template><p>Shown text here</p></template>\n"
        "<script setup>const a = 1</script >\n"
        '<script>alert("Spaced closing tag")</SCRIPT data-x>\n'
    )
    assert script_literals(source) == ["Spaced closing tag"]
    assert [kind for kind, _ in literals_in(source)] == ["template-text", "script"]


def test_each_line_of_a_multi_line_text_node_has_its_own_line_number() -> None:
    """A literal reports its own line, even after a multi-line interpolation (#18802 review)."""
    source = "<template>\n  <p>\n    First line here\n    {{\n      count\n    }}\n    Third real line\n  </p>\n</template>\n"
    assert [(hit.line, hit.text) for hit in template_hits(source)] == [(3, "First line here"), (7, "Third real line")]


def test_a_tag_that_only_starts_with_script_or_style_opens_no_block() -> None:
    """`<script-runner />` is a component, not a script: `\\b` matches `-`, so it opened a block that a later real
    `</script>` closed and blanked the template text between (#21797). Breaks the scan and the second derivation."""
    source = (
        "<template><script-runner /><style-preview /><p>Shown text here</p></template>\n"
        '<script>alert("Real message")</script>\n'
    )
    assert [text for kind, text in literals_in(source) if kind == "template-text"] == ["Shown text here"]
    assert script_literals(source) == ["Real message"]
    assert ("template-text", "Shown text here") in regex_literals(source)
