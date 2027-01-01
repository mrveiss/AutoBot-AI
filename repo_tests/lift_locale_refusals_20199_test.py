# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The locale generator names why a key falls back to English, and how many do (#20199, #17486)."""

from __future__ import annotations

import importlib.util
import json
import re

import pytest
from repo_tests._paths import repo_root

# What this guard reads, declared for scoping (#22586): only the frontend trees.
SUBJECTS = ("frontend",)

_SPEC = importlib.util.spec_from_file_location(
    "lift_locale_translations", repo_root() / "scripts" / "lift_locale_translations.py"
)
lift = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lift)


def test_reasons_are_distinguished() -> None:
    assert lift.refusal_reason("Cancel", ["Abbrechen"] * 4) is None
    assert lift.refusal_reason("Target", ["Cible", "Objectif"]) == "tie"
    assert lift.refusal_reason("Target", ["Target"]) == "no-translation"


def test_collect_refusals_groups_by_reason() -> None:
    app = {"a": "OK", "b": "Unknown text", "c": "Target", "d": "Settings"}
    by_text = {"Target": ["x", "y"], "Settings": ["z"]}
    locale = {"x": "Cible", "y": "Objectif", "z": "Paramètres"}
    got = lift.collect_refusals(app, by_text, locale)
    assert got == {"short": ["a"], "no-source": ["b"], "no-translation": [], "tie": ["c"]}


def test_overview_is_settled_in_de_and_es() -> None:
    """The SLM 'Overview' keys that disagreed now share one word."""
    base = repo_root() / "autobot-slm-frontend" / "src" / "locales"
    for locale, word in (("de", "Übersicht"), ("es", "Resumen")):
        tree = json.loads((base / f"{locale}.json").read_text(encoding="utf-8"))
        assert tree["performanceView"]["tabs"]["overview"] == word


def _fixture():
    app = {"unit": {"sec": "s", "other": "s"}, "word": "Target", "plain": "Untranslated text"}
    src_en = {"w.sec": "s", "w.x": "s", "w.word": "Target", "w.plain": "Untranslated text"}
    by_text = {}
    for k, v in src_en.items():
        by_text.setdefault(v, []).append(k)
    de = {"w.sec": "Sek", "w.x": "Zzz", "w.word": "Ziel", "w.plain": "Untranslated text"}
    return app, by_text, de, src_en


def test_short_source_lifts_only_through_an_explicit_key_mapping(monkeypatch) -> None:
    monkeypatch.setattr(lift, "KEY_MAPPINGS", {"unit.sec": "w.sec"})
    app, by_text, de, src_en = _fixture()
    out = lift.build_locale(app, by_text, de, src_en)
    assert out["unit"]["sec"] == "Sek"  # mapped: lifted despite one letter
    assert "other" not in out["unit"]  # unmapped short source: left to the English fallback
    assert out["word"] == "Ziel"  # translated in the main app: carried
    assert "plain" not in out  # untranslated there: absent, never an English copy (#17486)


def test_mapping_is_ignored_when_the_main_app_source_drifted(monkeypatch) -> None:
    monkeypatch.setattr(lift, "KEY_MAPPINGS", {"unit.sec": "w.sec"})
    app, by_text, de, src_en = _fixture()
    src_en["w.sec"] = "sec"
    assert "unit" not in lift.build_locale(app, by_text, de, src_en)  # nothing lifted: no empty object either


def test_refusals_no_longer_list_a_mapped_key(monkeypatch) -> None:
    monkeypatch.setattr(lift, "KEY_MAPPINGS", {"unit.sec": "w.sec"})
    app, by_text, de, src_en = _fixture()
    flat = {"unit.sec": "s", "unit.other": "s"}
    assert lift.collect_refusals(flat, by_text, de, src_en) == {
        "short": ["unit.other"],
        "no-source": [],
        "no-translation": [],
        "tie": [],
    }


def test_shipped_mappings_point_at_real_matching_keys() -> None:
    from autobot_shared.locale_tree import flatten

    slm = flatten(json.loads((repo_root() / "autobot-slm-frontend/src/locales/en.json").read_text(encoding="utf-8")))
    main = flatten(json.loads((repo_root() / "autobot-frontend/src/i18n/locales/en.json").read_text(encoding="utf-8")))
    for app_key, main_key in lift.KEY_MAPPINGS.items():
        assert slm[app_key] == main[main_key]


_DURATION_KEYS = (
    "agents.processMonitorTab.durationSeconds",
    "agents.processMonitorTab.durationMinutes",
)


def _ar_labels_not_translated(mappings, en: dict, ar: dict) -> list[str]:
    """The mapped keys whose Arabic label is missing, blank, not a string, or equal to the English one."""
    return [key for key in mappings if not (isinstance(ar.get(key), str) and ar[key].strip()) or ar[key] == en.get(key)]


def test_the_duration_keys_are_mapped() -> None:
    """Removing a key must fail here, not silently stop the Arabic check covering it (#21314)."""
    assert set(_DURATION_KEYS) <= set(lift.KEY_MAPPINGS)


def test_the_arabic_check_passes_a_translated_label() -> None:
    assert _ar_labels_not_translated({"k": "m"}, {"k": "s"}, {"k": "ث"}) == []


def test_the_arabic_check_reports_a_missing_label() -> None:
    assert _ar_labels_not_translated({"k": "m"}, {"k": "s"}, {}) == ["k"]


def test_the_arabic_check_reports_a_blank_label() -> None:
    assert _ar_labels_not_translated({"k": "m"}, {"k": "s"}, {"k": "  "}) == ["k"]


def test_the_arabic_check_reports_a_label_equal_to_the_english() -> None:
    assert _ar_labels_not_translated({"k": "m"}, {"k": "s"}, {"k": "s"}) == ["k"]


def test_shipped_arabic_duration_labels_stay_translated() -> None:
    """A removed or English source label must not be retained silently (#21192)."""
    from autobot_shared.locale_tree import flatten

    base = repo_root() / "autobot-slm-frontend" / "src" / "locales"
    en = flatten(json.loads((base / "en.json").read_text(encoding="utf-8")))
    ar = flatten(json.loads((base / "ar.json").read_text(encoding="utf-8")))
    assert _ar_labels_not_translated(_DURATION_KEYS, en, ar) == []
    assert _ar_labels_not_translated(lift.KEY_MAPPINGS, en, ar) == []


def test_a_second_run_changes_nothing(tmp_path) -> None:
    """The second of two runs over the same inputs finds nothing to write (#20199)."""
    slm_en = repo_root() / "autobot-slm-frontend" / "src" / "locales" / "en.json"
    app = tmp_path / "app"
    app.mkdir()
    (app / "en.json").write_text(slm_en.read_text(encoding="utf-8"), encoding="utf-8")
    args = ["--app", str(app), "--repo-root", str(repo_root())]

    assert lift.main([*args, "--check"]) == 1  # nothing generated yet: the check does find a difference
    assert lift.main(args) == 0
    first = {path.name: path.read_bytes() for path in app.iterdir()}
    assert lift.main([*args, "--check"]) == 0
    assert lift.main(args) == 0
    assert {path.name: path.read_bytes() for path in app.iterdir()} == first


#: The most of the SLM's prose strings, in percent, that each locale may show in English (#17486). Pinned
#: mid-window: halfway between the share #17486 measured over 1,960 prose values (the start) and the share
#: when the generator stopped copying English, over 2,837. So a few dozen lost translations fail, while
#: several hundred new English-only strings (English is the only required language) do not.
#: Boundary: prose is `_is_prose`; one-word strings and short labels are not counted.
_ENGLISH_SHARE_CEILING = {
    "ar": 96.9,
    "de": 92.7,
    "es": 92.8,
    "fa": 96.8,
    "fr": 94.1,
    "he": 96.8,
    "lv": 94.3,
    "pl": 93.9,
    "pt": 94.2,
    "ur": 96.8,
}


def _is_prose(value: str) -> bool:
    """At least 8 characters and two ASCII words once `{placeholders}` are stripped (#17486's predicate).

    What this leaves out is legitimately the same in every language: `API`, `OK`, a lone product name,
    a string of placeholders. A two-word proper noun is counted, and sits inside the ceiling.
    """
    return len(value) >= 8 and len(re.findall(r"[A-Za-z]+", re.sub(r"\{[^}]*\}", " ", value))) >= 2


def _english_prose(english: dict, built: dict) -> tuple[list[str], list[str]]:
    """(copied, absent): prose keys the built locale holds in English, or leaves to the English fallback."""
    prose = [key for key, value in english.items() if _is_prose(value)]
    return [k for k in prose if built.get(k) == english[k]], [k for k in prose if k not in built]


def _slm_and_built(locale: str) -> tuple[dict, dict]:
    """The SLM's English and *locale* as the generator builds it now, from tracked inputs only."""
    from autobot_shared.locale_tree import flatten

    source = repo_root() / lift.SOURCE_LOCALES
    read = lambda path: json.loads(path.read_text(encoding="utf-8"))  # noqa: E731
    app = read(repo_root() / "autobot-slm-frontend" / "src" / "locales" / "en.json")
    source_en = flatten(read(source / "en.json"))
    built = lift.build_locale(app, lift.english_index(source_en), flatten(read(source / f"{locale}.json")), source_en)
    return flatten(app), flatten(built)


def test_every_generated_locale_has_a_ceiling() -> None:
    assert set(_ENGLISH_SHARE_CEILING) == set(lift.TARGET_LOCALES)


@pytest.mark.parametrize("locale", sorted(_ENGLISH_SHARE_CEILING))
def test_the_slm_untranslated_share_does_not_rise(locale: str, record_property) -> None:
    english, built = _slm_and_built(locale)
    copied, absent = _english_prose(english, built)
    total = sum(_is_prose(value) for value in english.values())
    assert total > 2000, f"only {total} prose strings: the predicate or en.json stopped reaching the catalogue"
    record_property("slm_prose_in_english", f"{locale} copied={len(copied)} absent={len(absent)} of {total}")

    assert not copied, f"{locale}: {len(copied)} English copies, for example {copied[:5]} -- omit the key (#17486)"
    share = 100 * (len(copied) + len(absent)) / total
    assert share <= _ENGLISH_SHARE_CEILING[locale], (
        f"{locale}: {len(absent)} of {total} prose strings ({share:.2f}%) fall back to English, above the "
        f"ceiling {_ENGLISH_SHARE_CEILING[locale]}%. A translation was lost: a main-app translation now "
        "disagrees or is gone (`lift_locale_translations.py --refusals`). Do not raise the ceiling."
    )


def test_the_count_sees_a_copy_and_an_absence_and_not_a_rightly_identical_value() -> None:
    """The contrast pairs: what counts as untranslated, and what is the same in every language."""
    prose = "At least one role is required"
    assert _english_prose({"a": prose}, {"a": prose}) == (["a"], [])
    assert _english_prose({"a": prose}, {}) == ([], ["a"])
    assert _english_prose({"a": prose}, {"a": "Nepieciešama vismaz viena loma"}) == ([], [])
    same_everywhere = {"a": "OK", "b": "API", "c": "PostgreSQL", "d": "{node}: {port}"}
    assert _english_prose(same_everywhere, dict(same_everywhere)) == ([], [])
    assert _english_prose(same_everywhere, {}) == ([], [])


#: English strings whose main-app translations differed only in spelling, capitals, or a leftover English
#: word (#20199), with the locales where giving them one existing translation makes the SLM lift it.
_SETTLED = {
    "All Categories": "es",
    "Chat": "he",
    "Clear": "lv",
    "Disabled": "ar",
    "Idle": "fa",
    "In Progress": "es fr pl",
    "Index Name": "es fr lv pl pt",
    "Last Updated": "es fr lv pl pt",
    "No data": "de es fr lv pl pt",
    "Owner": "lv pl",
    "Refresh Stats": "es fr pl pt",
    "Remove": "lv pl",
    "Save Changes": "es fa fr he lv pl pt ur",
    "Success": "fr",
}


@pytest.mark.parametrize("locale", sorted(_ENGLISH_SHARE_CEILING))
def test_a_settled_string_is_translated_in_the_slm(locale: str) -> None:
    """Every SLM key with a settled English text is lifted; one disagreeing copy again would leave them out."""
    english, built = _slm_and_built(locale)
    texts = {text for text, locales in _SETTLED.items() if locale in locales.split()}
    keys = [key for key, value in english.items() if value in texts]
    assert {english[key] for key in keys} == texts, f"{locale}: a settled text is no longer in the SLM's en.json"
    assert not [key for key in keys if key not in built]
