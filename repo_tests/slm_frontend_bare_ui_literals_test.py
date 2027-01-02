# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""No NEW user-visible literal in the SLM console (#15665, #14781).

The detector itself moved to `repo_tests/_ui_literal_scan.py` (#12732) so the
per-file ratchet over both apps shares it instead of forking it; its boundary
(what counts, what does not) is documented there. This file keeps the zero
baseline, the reach declaration and the shape fixtures.

`autobot-slm-frontend` has never had an i18n gate. #15665 found the log
viewer's "No logs available" written as a bare English string and said so in its
title: *"no i18n gate covers this app"*. Fixing that one literal without a gate
leaves the next one to land unnoticed, which is why the two issues are one.

`check:i18n` (already wired in this app's `package.json`, pointing at the shared
`check-i18n-keys.mjs`) answers the OPPOSITE question: it fails when code uses a
key that `en.json` lacks. It cannot see a string that never became a key. This
guard is that direction.

WHAT COUNTS AS USER-VISIBLE, and the boundary is the whole design:

- a TEXT NODE inside a template, once tags, `{{ }}` interpolations and
  `{{ $t(...) }}` are removed;
- a string literal an interpolation shows, `{{ busy ? 'Saving' : 'Save' }}` (#17688). Until then this
  guard's zero was a zero for text nodes and attributes: the wider scan found seven more, now keys;
- the value of an attribute a user reads -- `placeholder`, `title`, `alt`,
  `aria-label`, `aria-description`, `label`. A static `title="Delete node"` is
  as visible as body text and is the shape that hides from a text-node-only
  scan.

  Those six are a CLOSED list, not a rule, and that is the guard's main blind
  spot (review finding on #17395). A literal in a custom component's own prop --
  `<StatusCard message="Node is unreachable" />`, or `caption`, `hint`, `tooltip`
  -- is user-visible and this guard does not look at it. There are none today:
  every non-listed attribute carrying prose in the app right now is a Vue
  `<transition>` CSS class (`enter-active-class` and friends), checked with a
  scanner built for that question rather than assumed. Adding a name here is the
  fix when one appears; the zero baseline below is zero for the shapes named
  above, not for every readable attribute.

WHAT DOES NOT COUNT, listed because an unstated exclusion is how a guard ends up
measuring nothing:

- anything under 4 characters, or with no two consecutive letters: `OK`, `%`,
  `·`, `x`, `1.2` are not prose and flagging them teaches people to route
  around the gate;
- a bound attribute (`:title`, `v-bind:title`) -- its value is an expression,
  and the expression may well be a `$t(...)` call;
- `<script>`, `<style>`, `<code>` and `<pre>` contents;
- an interpolation itself, as opposed to a literal it shows, a `$t(...)`/`t(...)` call, a URL, a
  path, or a single CamelCase/snake_case identifier.

WHERE THIS RUNS, because a gate that does not fire on the change it guards is
the shape #15665 is about. It declares a `*.vue` glob, and the python path
filter does not cover `autobot-slm-frontend/` -- a gap recorded deliberately in
`glob_declared_reads_15900_test.py`, since widening the filter to those trees
would cost twelve shards on nearly every pull request. So a .vue-only change
would not reach the python suite at all. `slm-frontend-check.yml`, which DOES
trigger on `autobot-slm-frontend/**`, runs this file directly for exactly that
reason. Two entry points, one guard, and the recorded glob dependency is what
makes the arrangement legible rather than lucky.

THERE IS NO BASELINE, and that is a measurement rather than an aspiration. The
sweep #15665 asked for found FIVE user-visible literals across 113 components:
one real `aria-label` (`App.vue`) and four sentences assembled around
interpolations -- `By {{ x }} at {{ y }}`, `{{ n }} (DB {{ d }})`,
`({{ ms }}ms)`, `{{ type }} - ID: {{ id }}` -- each of which reads as English
word order in every locale. All five are fixed in the same change, so this guard
starts at zero and an exemption list would be an empty mechanism inviting its
first entry.

The app is otherwise thoroughly internationalised: 3,185 keys for 113
components. Five is the honest number, and it is small because the work was
almost entirely already done -- not because the scan is blind. The fixtures at
the bottom are what distinguish those two.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_tests._paths import repo_root
from repo_tests._reach import declare
from repo_tests._tracked import tracked_paths_under
from repo_tests._ui_literal_scan import literals_in_source

_SRC = Path("autobot-slm-frontend") / "src"


def _scan() -> tuple[list[str], int]:
    """(offenders, components scanned)."""
    root = repo_root() / _SRC
    offenders: list[str] = []
    scanned = 0
    for path in tracked_paths_under(root, "*.vue"):
        scanned += 1
        offenders.extend(literals_in_source(path.read_text(encoding="utf-8"), path.relative_to(root).as_posix()))
    return offenders, scanned


def _components(root: Path | None = None) -> list[Path]:
    """Every `.vue` component this guard walks.

    Empty list on a tree without the directory rather than a raise, which is
    `_reach.declare`'s contract for a `discover` callable (#16154).
    """
    src = (root or repo_root()) / _SRC
    return tracked_paths_under(src, "*.vue")


#: Migrated from a hand-rolled minimum-components constant of 100 (#15928, via
#: #17395's CI). The population was RE-MEASURED rather than carried across --
#: 113 components today -- because copying the old number into `declare` pins a
#: value nobody checked against this tree, which is what the migration exists to
#: stop.
#:
#: The floor is computed from the base commit (#19676), not pinned here.
REACH = declare(
    "slm-frontend-components",
    discover=_components,
    what="Vue components under autobot-slm-frontend/src",
    growth=20,
)


def test_the_scan_reaches_the_components_it_guards() -> None:
    """A walk that matches nothing would make the assertion below vacuous.

    Bound to `REACH`, so `reach_declarations_test` proves the floor against the
    live population rather than this file asserting its own number.
    """
    components = REACH.examined(repo_root())
    REACH.completed(len(components))
    _, scanned = _scan()

    assert len(components) >= REACH.floor, (
        f"only {len(components)} component(s) found under {_SRC.as_posix()}, expected at least "
        f"{REACH.floor} -- this guard has stopped reaching its subject, so a pass means nothing "
        "was looked at rather than nothing was wrong"
    )
    assert scanned == len(components), (
        f"the scan read {scanned} of {len(components)} components -- the walk and the declared "
        "population have diverged, so the floor no longer describes what is examined"
    )


def test_no_user_visible_literal_remains() -> None:
    """#15665: every user-visible string goes through `$t(...)`."""
    offenders, _ = _scan()

    assert not offenders, (
        "user-visible text in the SLM console that is not translated:\n  "
        + "\n  ".join(offenders)
        + "\n\nRender it through `$t('key')` and add the key to "
        "autobot-slm-frontend/src/locales/en.json, then run "
        "`scripts/lift_locale_translations.py --app autobot-slm-frontend/src/locales` so every "
        "locale keeps the key. A sentence assembled around interpolations needs ONE key with "
        "parameters -- `$t('x', { a, b })` -- because word order differs by language."
    )


# --- Fixtures -----------------------------------------------------------------
#
# The tree is clean, so every assertion above reports a true negative either way
# -- which is exactly how a scanner that cannot scan looks correct. These feed it
# each shape it claims to catch, and each shape it claims to ignore.

_CAUGHT = {
    "text node": "<template><div>No logs available</div></template>",
    "placeholder": '<template><input placeholder="Enter a hostname" /></template>',
    "title attribute": '<template><button title="Delete this node">x</button></template>',
    "aria-label": '<template><nav aria-label="Main content">x</nav></template>',
    "nested deeply": "<template><div><section><p>Something went wrong</p></section></div></template>",
    "multiline tag": '<template>\n<button\n  class="x"\n  title="Retry the deploy"\n>ok</button>\n</template>',
    "text beside an interpolation": "<template><p>Resolved by {{ user }} yesterday</p></template>",
    # #17688: what an interpolation shows. The same shape as the button of #17535.
    "a branch of a conditional": "<template><b>{{ pushing ? 'Pushing…' : 'Confirm' }}</b></template>",
    "a fallback": "<template><b>{{ name || 'Unknown' }}</b></template>",
    "a template literal": "<template><b>{{ `Edit role: ${name}` }}</b></template>",
    # #17395: non-Latin visible text. The ASCII-only word test scored each of
    # these as "not prose", so a guard for internationalisation could not see an
    # untranslated label in four of the locales this repo ships.
    "arabic text node": "<template><button>حذف العقدة</button></template>",
    # An opaque element's CONTENT is not prose; its own attributes still are.
    "title on a pre element": '<template><pre title="Copy command">{{ out }}</pre></template>',
    "title on a code element": '<template><code title="Copy command">{{ out }}</code></template>',
    "label on a code element nested in a pre": '<template><pre><code aria-label="Shell output" /></pre></template>',
    "hebrew title attribute": '<template><button title="מחק את הצומת">x</button></template>',
}

_IGNORED = {
    "a translated string": "<template><div>{{ $t('a.b') }}</div></template>",
    "a key chosen inside t()": "<template><div>{{ $t(open ? 'area.close' : 'area.open') }}</div></template>",
    "an option of a call": "<template><div>{{ format(s, { style: 'clock' }) }}</div></template>",
    "a compared value": "<template><div>{{ mode === 'edit mode' ? a : b }}</div></template>",
    "a bound attribute": "<template><input :placeholder=\"$t('a.b')\" /></template>",
    "a short token": "<template><span>OK</span></template>",
    "an identifier": "<template><span>FleetOverview</span></template>",
    "a number": "<template><span>1.25</span></template>",
    # The other half of the non-Latin contrast pair: widening the word test to
    # every script must not make digits into prose, whatever script they are in.
    "non-latin digits": "<template><span>١٢٣٤٥</span></template>",
    "text inside pre and code": "<template><pre>Some command output</pre><code>autobot-backend</code></template>",
    "script contents": "<template><div>{{ x }}</div></template><script>const s = 'Delete this node'</script>",
}


@pytest.mark.parametrize("shape", sorted(_CAUGHT))
def test_the_detector_catches_each_shape_it_claims_to(shape: str) -> None:
    assert literals_in_source(_CAUGHT[shape], "fixture.vue"), (
        f"a {shape} is user-visible text and must be caught; a detector validated only on "
        "inputs it handles cannot report its own blind spot"
    )


@pytest.mark.parametrize("shape", sorted(_IGNORED))
def test_the_detector_ignores_each_shape_it_claims_to(shape: str) -> None:
    assert (
        literals_in_source(_IGNORED[shape], "fixture.vue") == []
    ), f"{shape} is not a bare literal; flagging it teaches people to route around the gate"


def test_a_component_without_a_template_is_not_an_error() -> None:
    """A `.vue` file that is script-only must read as clean, not as unscannable."""
    assert literals_in_source("<script setup lang=\"ts\">const a = 'Delete'</script>", "fixture.vue") == []
