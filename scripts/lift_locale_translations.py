#!/usr/bin/env python3
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Bring an app's locales to parity, lifting translations it can prove (#14781).

`autobot-slm-frontend` shipped one locale. Standing up the other ten by hand is
not a code change, and inventing 30,000 strings is not a translation -- so this
does the part that can be justified: for every key whose English source appears
**verbatim** in `autobot-frontend`'s locales, it takes that app's existing
translation.

WHAT CANNOT BE LIFTED IS LEFT OUT, NOT COPIED (#17486). The locale then has no
such key, and vue-i18n's ``fallbackLocale: 'en'`` renders the English string at
run time -- the same words a copy would have shown, which is what the main app
does (#22746). The difference is that a copy reads as a translated key to every
tool, and an absent one can be counted:
``--refusals`` does, per locale and reason. A translation lost against the base commit
fails ``repo_tests/slm_lost_translations_17486_test.py``.

THE LIFTING RULE, and its two refusals, because a wrong translation is worse
than a visible English one:

1. The English source must be at least ``MIN_SOURCE_LENGTH`` characters. Below
   that, identical English means nothing -- "OK", "ID", "%s" and bare numerals
   match across unrelated concepts. The one exception is an explicit
   ``KEY_MAPPINGS`` entry naming the main-app key for the same concept (#20199).
2. The candidate translation must carry the same ``{placeholders}`` as the
   source. A translation that drops or adds one is not a translation of this
   string.
3. Where several main-app keys share the English source and DISAGREE on the
   translation, the majority wins only at ``MAJORITY_THRESHOLD`` or above;
   otherwise the key is left out. A 22-to-2 split ("Abbrechen" over
   "Stornieren" for "Cancel") is a typo or a niche sense being outvoted, which
   is the case worth taking. A 3-to-2 split is genuine ambiguity, which is not.

WHAT THE MAJORITY RULE DOES NOT DO, because the threshold reads like a
correctness guarantee and is not one (review finding on #17395). It bounds
SPELLING drift, not SEMANTIC drift. It has no notion of context: it knows two
keys share an English source, never that they mean the same thing. A real
homonym is therefore decided by how the source corpus happens to be skewed --
`es` has `Save` translated as `Guardar` (a file) five times and `Ahorrar`
(money) once, so the 0.83 majority lifts `Guardar`, which is right here for a
reason the algorithm cannot check. A corpus leaning the other way would lift
the wrong sense just as confidently.

No wrong lift has been found in the generated output -- every
disagreement-that-still-lifted case in de/es/fr/pl/pt/lv resolves to a spelling
variant or a plausible UI sense -- but that is six locales spot-checked, not ten
verified, and confirming the rest needs a speaker of each language. The subset
worth reviewing is exactly the one this rule cannot self-verify: keys where
`hits / len(usable) < 1.0`, i.e. the candidates disagreed and a majority still
won.

Deterministic: the same inputs produce the same files, so the generated locales
can be regenerated and diffed rather than trusted. Run with `--check` in CI to
assert they are still what this rule produces.

IT IS NOT A RULE FOR `autobot-frontend` ITSELF (#17689). That app is the source
the rule reads, so holding its own locales to the rule asks each file to agree
with itself, and it answers wrongly. It would drop existing translations: the
text has several translations there and none reaches the majority, or it is
shorter than `MIN_SOURCE_LENGTH`, or its placeholders differ from the English
ones (109 to 463 keys per locale when measured for #17486). It would also write
a translation into every key that has none and shares its English with one that
has. The main app's own gates are
`repo_tests/locale_english_copies_test.py` (no English copies),
`repo_tests/i18n_untranslated_ratchet_test.py` (a key that has a translation
keeps it) and `locale-parity.test.ts` (no key that `en.json` lacks).

Usage:
    scripts/lift_locale_translations.py --app autobot-slm-frontend/src/locales
    scripts/lift_locale_translations.py --app <dir> --check
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autobot_shared.locale_tree import flatten  # noqa: E402

#: The app whose locales are the translation source.
SOURCE_LOCALES = Path("autobot-frontend") / "src" / "i18n" / "locales"

#: The ten non-English locales every app carries (#14781).
TARGET_LOCALES = ("ar", "de", "es", "fa", "fr", "he", "lv", "pl", "pt", "ur")

#: Below this, an identical English string is not evidence of the same concept.
MIN_SOURCE_LENGTH = 4

#: App key -> main-app key, for a SHORT source the length refusal would otherwise
#: leave in English (#20199). The pair is a statement that both keys are the same
#: concept (here: a duration unit), which identical text alone cannot prove for a
#: one-letter string. Each entry is honoured only while the main-app key still
#: carries the same English source, so a drifted pair falls back to English.
KEY_MAPPINGS: dict[str, str] = {
    "agents.processMonitorTab.durationSeconds": "workflow.history.durationSeconds",
    "agents.processMonitorTab.durationMinutes": "workflow.history.durationMinutes",
    "tools.admin.agentsTool.successRate": "slmAgentsTool.successRate",  # #22141: "Success Rate" splits de/pl
    # #22084: "Cancel" matches too many unrelated keys whose he/ur translations are
    # still English; this names the one dedicated source key for the prune dialog.
    # The main-app `driftPrune` block exists only as a lift source for the SLM locales.
    "fullTreeDriftPanel.prune.cancel": "driftPrune.cancel",
    # SLM Browser and Voice tool strings: dedicated main-app source keys, because short or reworded sources
    # ("Spoken:", "Voice ID") would otherwise match unrelated keys or stay English. Lift source only.
    "tools.admin.browserTool.invalidUrl": "slmVoiceBrowserTools.invalidUrl",
    "tools.admin.voiceTool.recognitionUnsupported": "slmVoiceBrowserTools.recognitionUnsupported",
    "tools.admin.voiceTool.recognitionError": "slmVoiceBrowserTools.recognitionError",
    "tools.admin.voiceTool.speakFailed": "slmVoiceBrowserTools.speakFailed",
    "tools.admin.voiceTool.playbackFailed": "slmVoiceBrowserTools.playbackFailed",
    "tools.admin.voiceTool.spoken": "slmVoiceBrowserTools.spoken",
    "tools.admin.voiceTool.speakToInteractWith": "slmVoiceBrowserTools.speakToInteractWith",
    "tools.admin.voiceTool.voiceId": "slmVoiceBrowserTools.voiceId",
}

#: How dominant one translation must be among disagreeing candidates.
MAJORITY_THRESHOLD = 0.8

#: Locales written right-to-left. The direction travels in the locale file's own
#: `_meta.dir`, which is where `getLocaleDir()` reads it from -- not from a list
#: in the app, so an app cannot disagree with its own locale about which way its
#: text runs (#1812).
RTL_LOCALES = frozenset({"ar", "fa", "he", "ur"})


def _placeholders(text: str) -> tuple[str, ...]:
    """The `{name}` tokens in *text*, sorted -- a translation must keep them all."""
    return tuple(sorted(part.split("}")[0] for part in text.split("{")[1:] if "}" in part))


def _lift(source: str, candidates: list[str]) -> str | None:
    """The translation to use for *source*, or None to leave the key to the English fallback."""
    usable = [c for c in candidates if c and c != source and _placeholders(c) == _placeholders(source)]
    if not usable:
        return None
    counted = Counter(usable)
    best, hits = counted.most_common(1)[0]
    if len(counted) == 1 or hits / len(usable) >= MAJORITY_THRESHOLD:
        return best
    return None


def _source_keys(path: str, value: str, by_text: dict[str, list[str]], source_en: dict) -> list[str]:
    """The main-app keys whose translations may be lifted for app key *path*.

    The ONE lookup (#20199): an explicit ``KEY_MAPPINGS`` entry wins and bypasses
    the length refusal; otherwise keys sharing the English *value* verbatim, for
    a source of at least ``MIN_SOURCE_LENGTH`` characters.
    """
    mapped = KEY_MAPPINGS.get(path)
    if mapped is not None:
        return [mapped] if source_en.get(mapped) == value else []
    if len(value) < MIN_SOURCE_LENGTH:
        return []
    return by_text.get(value, [])


def refusal_reason(source: str, candidates: list[str]) -> str | None:
    """Why *source* is not lifted, or None when it is (#20199).

    `short` and `no-source` are decided before candidates exist; this covers the
    two refusals that need them: `no-translation` (no usable candidate) and
    `tie` (candidates disagree below the majority threshold).
    """
    if _lift(source, candidates) is not None:
        return None
    usable = [c for c in candidates if c and c != source and _placeholders(c) == _placeholders(source)]
    return "tie" if usable else "no-translation"


def collect_refusals(
    app_en_flat: dict, by_text: dict[str, list[str]], source_locale: dict, source_en: dict | None = None
) -> dict[str, list[str]]:
    """App keys left to the English fallback, grouped by reason, for one locale (#20199)."""
    out: dict[str, list[str]] = {"short": [], "no-source": [], "no-translation": [], "tie": []}
    for key, value in app_en_flat.items():
        if not isinstance(value, str):
            continue
        keys = _source_keys(key, value, by_text, source_en or {})
        if not keys and len(value) < MIN_SOURCE_LENGTH:
            out["short"].append(key)
        elif not keys:
            out["no-source"].append(key)
        else:
            cands = [source_locale.get(k) for k in keys if isinstance(source_locale.get(k), str)]
            reason = refusal_reason(value, cands)
            if reason:
                out[reason].append(key)
    return out


def english_index(source_en: dict[str, Any]) -> dict[str, list[str]]:
    """The main app's keys grouped by their English text: what a lift is looked up in."""
    by_text: dict[str, list[str]] = {}
    for key, value in source_en.items():
        if isinstance(value, str):
            by_text.setdefault(value, []).append(key)
    return by_text


def build_locale(
    app_en: dict,
    source_en_by_text: dict[str, list[str]],
    source_locale: dict[str, Any],
    source_en: dict[str, Any] | None = None,
) -> dict:
    """The lifted part of the app's English tree: a key that cannot be lifted is absent (#17486)."""

    def lifted(path: str, value: str) -> str | None:
        keys = _source_keys(path, value, source_en_by_text, source_en or {})
        return _lift(value, [source_locale.get(k) for k in keys if isinstance(source_locale.get(k), str)])

    def walk(node: dict, prefix: str = "") -> dict:
        out: dict[str, Any] = {}
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                subtree = walk(value, path)
                if subtree:
                    out[key] = subtree
            elif isinstance(value, str) and (translation := lifted(path, value)) is not None:
                out[key] = translation
        return out

    return walk(app_en)


def _print_refusals(app_en_flat: dict, by_text: dict[str, list[str]], source_dir: Path, source_en: dict) -> None:
    """One line per locale: how many keys fall back to English, by refusal reason."""
    for locale in TARGET_LOCALES:
        source_locale = flatten(json.loads((source_dir / f"{locale}.json").read_text(encoding="utf-8")))
        groups = collect_refusals(app_en_flat, by_text, source_locale, source_en)
        counts = " ".join(f"{reason}={len(keys)}" for reason, keys in groups.items())
        print(f"{locale}: {counts}")  # noqa: print -- stdout IS this CLI's interface


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, help="the app's locales directory (must contain en.json)")
    parser.add_argument("--repo-root", default=".", help="repository root (default: cwd)")
    parser.add_argument(
        "--refusals", action="store_true", help="print per-locale counts of keys kept in English, by reason"
    )
    parser.add_argument("--check", action="store_true", help="fail instead of writing when a file would change")
    args = parser.parse_args(argv)

    root = Path(args.repo_root).resolve()
    app_dir = (root / args.app).resolve()
    source_dir = root / SOURCE_LOCALES

    app_en_tree = json.loads((app_dir / "en.json").read_text(encoding="utf-8"))
    app_en_flat = flatten(app_en_tree)
    source_en = flatten(json.loads((source_dir / "en.json").read_text(encoding="utf-8")))

    by_text = english_index(source_en)

    if args.refusals:
        _print_refusals(app_en_flat, by_text, source_dir, source_en)
        return 0

    drifted: list[str] = []
    for locale in TARGET_LOCALES:
        source_locale = flatten(json.loads((source_dir / f"{locale}.json").read_text(encoding="utf-8")))
        built = build_locale(app_en_tree, by_text, source_locale, source_en)
        built["_meta"] = {"dir": "rtl" if locale in RTL_LOCALES else "ltr", "source": "lifted from autobot-frontend"}
        rendered = json.dumps(built, ensure_ascii=False, indent=2) + "\n"
        target = app_dir / f"{locale}.json"
        if args.check:
            if not target.exists() or target.read_text(encoding="utf-8") != rendered:
                drifted.append(locale)
            continue
        target.write_text(rendered, encoding="utf-8")
        count = len(flatten(built)) - len(flatten({"_meta": built["_meta"]}))
        print(f"{locale}: {count} lifted translations")  # noqa: print -- stdout IS this CLI's interface

    if drifted:
        print(  # noqa: print -- stdout IS this CLI's interface
            "these locales are not what the lifting rule produces: " + ", ".join(drifted),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
