# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The frontend spec rules: what each package's Vitest config collects, read from the config itself (#21509, #22910).

Restored from the pre-board lane's own-specs guards (``preboard_own_specs_21509_test.py`` and its ``_config_``
sibling) with the matcher they exercise (``pipeline-scripts/vitest_spec_rules.py``). What outlives the lane is the
CENSUS: every tracked spec-looking file of a frontend package is either collected by its package's ``include`` or
named by its ``exclude``. A spec that neither runs nor is excluded on purpose runs nowhere, and nothing else in CI
would say so. The rule reader is held with it, so the census cannot pass because the reader read nothing.
"""

from __future__ import annotations

import pytest
import vitest_spec_rules as specrules
from repo_tests._paths import repo_root

from tools.lint._scan_helpers import tracked_paths

_ROOT = repo_root()
_PACKAGES = ("autobot-frontend", "autobot-slm-frontend", "libs/autobot-ui")
_CONFIG = """import { defineConfig } from 'vitest/config'

export default defineConfig({
  test: {
    // include: ['commented/**/*.spec.ts'],
    coverage: { include: ['never/**/*.spec.ts'], exclude: ['cov/**'] },
    include: ['src/**/*.{test,spec}.ts'],
    exclude: [...configDefaults.exclude, 'e2e/**', '**/*.playwright.spec.ts'],
  },
})
"""


def test_the_rules_are_read_from_the_test_object_without_comments_or_nested_objects(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(_CONFIG, encoding="utf-8")
    include, exclude = specrules.package_rules(config)
    assert include == ["src/**/*.{test,spec}.ts"]
    assert exclude == ["e2e/**", "**/*.playwright.spec.ts", *specrules.DEFAULT_EXCLUDE]


def test_a_glob_survives_comments_that_hold_an_apostrophe_a_block_marker_or_trail_a_rule(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(
        "export default { test: {\n"
        "  // the worker's stdout -- and a stray /* opener, which is prose here\n"
        "  include: ['src/**/*.spec.ts'], /* a real block comment */\n"
        "  exclude: ['e2e/**'], // trailing, with a don't\n"
        "} }\n",
        encoding="utf-8",
    )
    text = specrules.code_text(config.read_text(encoding="utf-8"), name=config.name, strip_trailing=True)
    assert "'src/**/*.spec.ts'" in text and "'e2e/**'" in text, text
    for gone in ("worker", "real block comment", "trailing", "don't"):
        assert gone not in text, f"{gone!r} survived comment removal: {text}"
    assert specrules.package_rules(config) == (["src/**/*.spec.ts"], ["e2e/**"])


def test_a_config_without_include_or_exclude_gets_vitests_defaults(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text("export default defineConfig({ test: { globals: true } })\n", encoding="utf-8")
    assert specrules.package_rules(config) == (list(specrules.DEFAULT_INCLUDE), list(specrules.DEFAULT_EXCLUDE))


def test_a_declared_exclude_without_the_default_spread_is_exactly_what_it_says(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text("export default { test: { include: ['a/**'], exclude: ['b/**'] } }\n", encoding="utf-8")
    assert specrules.package_rules(config) == (["a/**"], ["b/**"])


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        ("src/a.spec.ts", "src/**/*.{test,spec}.ts", True),
        ("src/x/y/a.test.ts", "src/**/*.{test,spec}.ts", True),
        ("src/a.spec.tsx", "src/**/*.{test,spec}.ts", False),
        ("lib/a.spec.ts", "src/**/*.{test,spec}.ts", False),
        ("e2e/a.spec.ts", "e2e/**", True),
        ("src/e2e/a.spec.ts", "e2e/**", False),
        ("src/a.e2e.test.ts", "**/*.e2e.test.ts", True),
        ("a.e2e.test.ts", "**/*.e2e.test.ts", True),
        ("src/node_modules/x/a.spec.ts", "**/node_modules/**", True),
        ("src/a.spec.ts", "src/?.spec.ts", True),
        ("src/ab.spec.ts", "src/?.spec.ts", False),
        ("src/ab.spec.ts", "src/*.spec.ts", True),
        ("src/deep/a.spec.ts", "src/*.spec.ts", False),
    ],
)
def test_the_glob_reads_double_star_star_question_and_braces_as_vitest_does(path, pattern, expected) -> None:
    assert specrules.glob_matches(path, [pattern]) is expected


@pytest.mark.parametrize(
    "path,pattern,expected",
    [
        ("src/a.spec.ts", "src/**/*.spec.@(ts|tsx)", True),
        ("src/x/a.spec.tsx", "src/**/*.spec.@(ts|tsx)", True),
        ("src/a.spec.js", "src/**/*.spec.@(ts|tsx)", False),
        ("src/a.spec.ts", "src/*.spec.ts?(x)", True),
        ("src/a.spec.tsx", "src/*.spec.ts?(x)", True),
        ("src/a.spec.tsxx", "src/*.spec.ts?(x)", False),
        ("src/a.spec.ts", "src/a.spec.t+(s)", True),
        ("src/a.spec.t", "src/a.spec.t+(s)", False),
        ("src/a.spec.t", "src/a.spec.t*(s)", True),
        ("src/b.ts", "src/[ab].ts", True),
        ("src/c.ts", "src/[ab].ts", False),
        ("src/c.ts", "src/[!ab].ts", True),
        ("src/a.ts", "src/[!ab].ts", False),
        ("src/a.test.mts", "**/*.{test,spec}.?(c|m)[jt]s?(x)", True),
        ("src/a.test.tsx", "**/*.{test,spec}.?(c|m)[jt]s?(x)", True),
        ("src/a.test.cjs", "**/*.{test,spec}.?(c|m)[jt]s?(x)", True),
        ("src/a.test.mjsx", "**/*.{test,spec}.?(c|m)[jt]s?(x)", True),
        ("src/a.test.json", "**/*.{test,spec}.?(c|m)[jt]s?(x)", False),
    ],
)
def test_the_glob_reads_extended_groups_and_classes_as_vitest_does(path, pattern, expected) -> None:
    assert specrules.glob_matches(path, [pattern]) is expected


@pytest.mark.parametrize(
    "pattern", ["src/!(a).spec.ts", "src/**/*.spec.@(ts|!(tsx))", "src/@(a|b.spec.ts", "src/[z-a].ts"]
)
def test_a_glob_operator_the_matcher_cannot_read_is_refused_loudly(tmp_path, pattern) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(f"export default {{ test: {{ include: ['{pattern}'] }} }}\n", encoding="utf-8")
    with pytest.raises(specrules.UnreadableConfig):
        specrules.package_rules(config)
    with pytest.raises(specrules.UnreadableConfig):
        specrules.glob_matches("src/a.spec.ts", [pattern])


def test_the_vitest_defaults_are_the_two_the_locked_versions_ship() -> None:
    assert specrules.DEFAULT_EXCLUDE == ("**/node_modules/**", "**/.git/**")
    assert specrules.DEFAULT_INCLUDE == ("**/*.{test,spec}.?(c|m)[jt]s?(x)",)


def test_a_spec_under_a_directory_the_old_defaults_excluded_is_collected_when_only_the_defaults_are_spread(
    tmp_path,
) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(
        "export default { test: { include: ['src/**/*.spec.ts'], exclude: [...configDefaults.exclude] } }\n",
        encoding="utf-8",
    )
    rules = specrules.package_rules(config)
    for relative in ("src/cypress/new.spec.ts", "src/dist/new.spec.ts", "src/.idea/new.spec.ts"):
        assert specrules.collected(rules, relative), relative
    assert not specrules.collected(rules, "src/node_modules/x/new.spec.ts")
    assert not specrules.collected(rules, "src/.git/new.spec.ts")


@pytest.mark.parametrize("name", ["vitest.config.mts", "vitest.config.cts"])
def test_comments_are_stripped_from_every_config_suffix_vitest_looks_for(tmp_path, name) -> None:
    config = tmp_path / name
    config.write_text(
        "export default { test: {\n"
        "  // include: ['dead/**/*.spec.ts'],\n"
        "  /* include: ['also-dead/x.spec.ts'], */\n"
        "  include: ['live/**/*.spec.ts'],\n"
        "} }\n",
        encoding="utf-8",
    )
    assert specrules.package_rules(config)[0] == ["live/**/*.spec.ts"]


def test_braces_expand_in_groups_and_nested() -> None:
    assert specrules.expand_braces("a.{b,c}.d") == ["a.b.d", "a.c.d"]
    assert specrules.expand_braces("x{a,{b,c}}") == ["xa", "xb", "xc"]
    assert specrules.expand_braces("{a,b}.{c,d}") == ["a.c", "a.d", "b.c", "b.d"]
    assert specrules.expand_braces("plain") == ["plain"]


@pytest.mark.parametrize("package", _PACKAGES)
def test_each_real_package_config_yields_rules_that_collect_a_spec_and_skip_the_rest(package) -> None:
    rules = specrules.package_rules(_ROOT / package / "vitest.config.ts")
    assert rules[0], f"{package}: the config's include list was not read"
    assert specrules.collected(rules, "src/deep/x/a.spec.ts"), f"{package}: an ordinary spec is not collected"
    assert not specrules.collected(rules, "src/deep/node_modules/a.spec.ts")
    assert not specrules.collected(rules, "docs/a.spec.ts")


def test_the_frontend_config_excludes_what_the_suite_excludes() -> None:
    rules = specrules.package_rules(_ROOT / "autobot-frontend" / "vitest.config.ts")
    assert not specrules.collected(rules, "e2e/a.spec.ts")
    assert not specrules.collected(rules, "src/test/e2e/a.spec.ts")
    assert not specrules.collected(rules, "src/a.playwright.spec.ts")
    assert specrules.collected(rules, "src/components/__tests__/a.spec.ts")
    assert specrules.collected(rules, "scripts/canonical/__tests__/runner.test.mjs")


def test_every_tracked_spec_looking_file_in_a_frontend_package_is_collected_or_excluded() -> None:
    """The census behind the red-on-unrun rule: touching a tracked spec-looking file must not be reported as unrun falsely."""
    seen = 0
    neither: list[str] = []
    for package in _PACKAGES:
        rules = specrules.package_rules(_ROOT / package / "vitest.config.ts")
        for path in tracked_paths(_ROOT, package):
            if not specrules.SPEC_NAME.search(path):
                continue
            seen += 1
            relative = path[len(package) + 1 :]
            if not specrules.collected(rules, relative) and not specrules.glob_matches(relative, rules[1]):
                neither.append(path)
    assert seen > 50, f"the census saw {seen} spec-looking files; it scanned nothing like the tree"
    assert (
        not neither
    ), f"{len(neither)} tracked spec file(s) no include rule collects and no exclude rule names: {neither}"


def test_an_unreadable_test_rule_is_refused_not_defaulted(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    cases = {
        "test is not an object": "export default defineConfig({ test: base })\n",
        "include is a variable": "export default { test: { include: shared } }\n",
        "include is a call": "export default { test: { include: pick(['a/**']) } }\n",
        "exclude spreads another list": "export default { test: { exclude: [...other, 'a/**'] } }\n",
        "include spreads the defaults": "export default { test: { include: [...configDefaults.include] } }\n",
    }
    for label, text in cases.items():
        config.write_text(text, encoding="utf-8")
        with pytest.raises(specrules.UnreadableConfig):
            specrules.package_rules(config)
        assert label


def test_a_config_with_no_test_object_gets_the_defaults_like_vitest(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text("export default defineConfig({ plugins: [vue()] })\n", encoding="utf-8")
    assert specrules.package_rules(config) == (list(specrules.DEFAULT_INCLUDE), list(specrules.DEFAULT_EXCLUDE))


@pytest.mark.parametrize(
    "test_body",
    [
        "include: ['src/**/*.spec.ts'], exclude: ['src/new.spec.ts'], ...overrides",
        "...mergeConfig(a, b), include: ['src/**/*.spec.ts']",
        "include: ['src/**/*.spec.ts'],\n    ...(flag ? { exclude: [] } : {})",
    ],
)
def test_an_object_spread_in_the_test_object_is_refused(tmp_path, test_body) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(f"export default {{ test: {{ {test_body} }} }}\n", encoding="utf-8")
    with pytest.raises(specrules.UnreadableConfig):
        specrules.package_rules(config)


def test_a_spread_inside_the_exclude_array_or_a_nested_object_is_not_an_object_spread(tmp_path) -> None:
    config = tmp_path / "vitest.config.ts"
    config.write_text(
        "export default { test: { include: ['src/**/*.spec.ts'], exclude: [...configDefaults.exclude, 'a/**'],\n"
        "  coverage: { ...base, exclude: [...x] } } }\n",
        encoding="utf-8",
    )
    assert specrules.package_rules(config) == (["src/**/*.spec.ts"], ["a/**", *specrules.DEFAULT_EXCLUDE])
