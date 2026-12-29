# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""WCAG AA contrast gate for design tokens (#12730, umbrella step 4).

#12711 reported the symptom this catches: text rendered dark-on-dark and
light-on-light. Checking the *token definitions* rather than rendered pixels is
deliberate — tokens are where the contrast decision is actually made, and it
needs no browser, so it can gate every PR cheaply.

The maths is pinned against published WCAG reference values rather than against
this implementation's own output, so a refactor cannot quietly redefine what
"AA" means.
"""

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_token_contrast", Path(__file__).parent / "check_token_contrast.py"
)
contrast = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(contrast)


class TestContrastMaths:
    """Reference values from the WCAG 2.1 definition — not self-generated."""

    def test_black_on_white_is_the_maximum(self):
        assert round(contrast.contrast_ratio("#000000", "#ffffff"), 2) == 21.0

    def test_identical_colours_have_no_contrast(self):
        assert contrast.contrast_ratio("#3b82f6", "#3b82f6") == 1.0

    def test_ratio_is_symmetric(self):
        """Order must not matter — the spec defines lighter-over-darker."""
        a = contrast.contrast_ratio("#10b981", "#000000")
        b = contrast.contrast_ratio("#000000", "#10b981")

        assert a == b

    @pytest.mark.parametrize("shorthand,longhand", [("#fff", "#ffffff"), ("#000", "#000000"), ("#0f8", "#00ff88")])
    def test_shorthand_hex_expands(self, shorthand, longhand):
        assert contrast.relative_luminance(shorthand) == contrast.relative_luminance(longhand)

    def test_alpha_channel_is_ignored_not_misparsed(self):
        """#rrggbbaa must read as its rgb, not shift the channels."""
        assert contrast.relative_luminance("#10b981ff") == contrast.relative_luminance("#10b981")


class TestTokenParsing:
    CSS = """
    :root {
      --color-success: #10b981;
      --text-on-success: #000000;
      --bg-overlay: rgba(0, 0, 0, 0.5);
      --color-primary: #3b82f6;
    }
    @media (color-gamut: p3) {
      :root { --color-success: oklch(69.6% 0.149 162.5); }
    }
    """

    def test_hex_tokens_are_collected(self):
        tokens = contrast.parse_hex_tokens(self.CSS)

        assert tokens["--color-success"] == "#10b981"
        assert tokens["--text-on-success"] == "#000000"

    def test_first_definition_wins_over_theme_overrides(self):
        """The later oklch block must not silently replace the base value."""
        assert contrast.parse_hex_tokens(self.CSS)["--color-success"] == "#10b981"

    def test_non_hex_tokens_are_reported_not_dropped(self):
        """Silent skipping would imply coverage the gate does not have."""
        skipped = contrast.parse_non_hex_tokens(self.CSS)

        assert "--bg-overlay" in skipped
        assert "--color-success" not in skipped, "a token with a hex base is checked, not skipped"


class TestPairDerivation:
    def test_text_on_x_pairs_with_color_x(self):
        tokens = {"--text-on-success": "#000000", "--color-success": "#10b981"}

        assert ("--text-on-success", "--color-success", contrast.AA_NORMAL) in contrast.build_pairs(tokens)

    def test_status_pair_prefers_the_solid_fill_when_declared(self):
        tokens = {"--text-on-error": "#ffffff", "--color-error": "#ef4444", "--color-error-solid": "#da3535"}

        assert ("--text-on-error", "--color-error-solid", contrast.AA_NORMAL) in contrast.build_pairs(tokens)

    def test_non_status_fill_keeps_the_ui_component_threshold(self):
        tokens = {"--text-on-primary": "#ffffff", "--color-primary": "#3b82f6"}

        assert ("--text-on-primary", "--color-primary", contrast.AA_LARGE) in contrast.build_pairs(tokens)

    def test_unpaired_token_is_not_invented(self):
        """No --color-brand means no pair — never compare against a guess."""
        pairs = contrast.build_pairs({"--text-on-brand": "#ffffff"})

        assert pairs == []

    def test_text_inverse_is_excluded_by_design(self):
        """It exists to sit on an inverted surface; measuring it would misreport."""
        tokens = {"--text-inverse": "#0f172a", "--bg-primary": "#0f172a"}

        assert contrast.build_pairs(tokens) == []


class TestRealTokens:
    """The gate against the actual stylesheet — this is what CI enforces."""

    def test_every_derived_pair_meets_aa(self):
        css = contrast.TOKENS_CSS.read_text(encoding="utf-8")
        tokens = contrast.parse_hex_tokens(css)
        pairs = contrast.build_pairs(tokens)

        assert pairs, "no pairs derived — the naming convention or file path has changed"

        failures = [
            (fg, bg, contrast.contrast_ratio(tokens[fg], tokens[bg]), need)
            for fg, bg, need in pairs
            if contrast.contrast_ratio(tokens[fg], tokens[bg]) < need
        ]

        assert not failures, "tokens below WCAG AA: " + ", ".join(
            f"{fg} on {bg} = {ratio:.2f}:1 < {need}" for fg, bg, ratio, need in failures
        )


class TestOklchConversion:
    """oklch -> sRGB, so wide-gamut overrides are measurable (#12922).

    #12915 fixed `--text-on-success` in the hex block, but the wide-gamut block
    re-declared the same pair in oklch and kept shipping white-on-green at
    2.54:1 on P3 displays. Those overrides were not merely unchecked — they
    shadow names already in the hex map, so they never reached the "NOT CHECKED"
    list either. They were invisible.
    """

    @pytest.mark.parametrize(
        "oklch,expected",
        [
            ("oklch(100% 0 0)", "#ffffff"),
            ("oklch(0% 0 0)", "#000000"),
            ("oklch(69.6% 0.149 162.5)", "#10b981"),
        ],
    )
    def test_known_colours_round_trip_to_their_srgb_hex(self, oklch, expected):
        """Pinned against the sRGB values the same tokens carry in the hex block."""
        assert contrast.oklch_to_hex(oklch) == expected

    def test_non_oklch_values_return_none(self):
        """rgba()/hex must fall through to their own handling, not be misparsed."""
        assert contrast.oklch_to_hex("#10b981") is None
        assert contrast.oklch_to_hex("rgba(0, 0, 0, 0.5)") is None

    def test_out_of_gamut_components_are_clamped(self):
        """A browser clamps when rendering oklch on sRGB; the ratio must match that."""
        result = contrast.oklch_to_hex("oklch(100% 0.4 120)")

        assert result is not None and len(result) == 7

    def test_wide_gamut_overrides_are_parsed_from_the_stylesheet(self):
        css = contrast.TOKENS_CSS.read_text(encoding="utf-8")

        overrides = contrast.parse_oklch_tokens(css)

        assert "--text-on-success" in overrides
        assert "--color-success" in overrides

    def test_parsed_oklch_tokens_are_not_reported_as_unchecked(self):
        """Otherwise the gate would claim coverage it has, then list it as missing."""
        css = contrast.TOKENS_CSS.read_text(encoding="utf-8")

        overrides = contrast.parse_oklch_tokens(css)
        skipped = contrast.parse_non_hex_tokens(css)

        assert not (set(overrides) & set(skipped))

    def test_wide_gamut_pairs_meet_aa(self):
        """The gate that would have caught #12922 at the time."""
        css = contrast.TOKENS_CSS.read_text(encoding="utf-8")
        merged = {**contrast.parse_hex_tokens(css), **contrast.parse_oklch_tokens(css)}

        failures = [
            (fg, bg, contrast.contrast_ratio(merged[fg], merged[bg]), need)
            for fg, bg, need in contrast.build_pairs(merged)
            if contrast.contrast_ratio(merged[fg], merged[bg]) < need
        ]

        assert not failures, "wide-gamut pairs below AA: " + ", ".join(
            f"{fg} on {bg} = {r:.2f}:1 < {n}" for fg, bg, r, n in failures
        )


class TestPerThemeStatusPairs:
    """#19872: every theme's on-status pairs are measured, not only the default :root."""

    PASSING = """
    [data-theme="fx"] {
      --palette-red: #cb3326;
      --color-error: #ef4444;
      --color-error-solid: var(--palette-red);
      --text-on-error: #ffffff;
    }
    """
    FAILING = """
    [data-theme="fx"] {
      --color-error: #ef4444;
      --color-error-solid: #ef4444;
      --text-on-error: #ffffff;
    }
    """
    MISSING_SOLID = """
    [data-theme="fx"] {
      --color-error: #cb3326;
      --text-on-error: #ffffff;
    }
    """

    @staticmethod
    def _run(tmp_path, css):
        path = tmp_path / "fx.css"
        path.write_text(css, encoding="utf-8")
        theme = contrast.ThemeSpec("fx", [(path, '[data-theme="fx"]', "")])
        # Only the error semantic is declared; the others are reported as unevaluable.
        return contrast.check_status_themes([theme])

    def test_passing_fixture_pair_clears_aa(self, tmp_path):
        lines, failures = self._run(tmp_path, self.PASSING)

        assert not [f for f in failures if "--text-on-error" in f]
        assert any("ok" in line and "--text-on-error" in line for line in lines)

    def test_failing_fixture_pair_is_reported_under_4_5(self, tmp_path):
        _, failures = self._run(tmp_path, self.FAILING)

        assert any("--text-on-error on --color-error-solid = 3.76:1 < 4.5" in f for f in failures)

    def test_pair_is_measured_against_the_solid_token_not_the_text_colour(self, tmp_path):
        """--color-error alone is 3.76:1 under white; only the -solid shade is held to AA."""
        lines, failures = self._run(tmp_path, self.PASSING)

        assert not [f for f in failures if "--text-on-error" in f]
        assert any("--text-on-error #ffffff on --color-error-solid #cb3326" in line for line in lines)

    def test_theme_without_a_solid_token_fails(self, tmp_path):
        _, failures = self._run(tmp_path, self.MISSING_SOLID)

        assert any("cannot evaluate --text-on-error on --color-error-solid" in f for f in failures)

    def test_undeclared_status_pair_fails_rather_than_passing_silently(self, tmp_path):
        _, failures = self._run(tmp_path, self.PASSING)

        assert any("cannot evaluate --text-on-success" in f for f in failures)

    def test_nested_at_rule_blocks_keep_their_ancestry(self):
        blocks = contrast.parse_blocks("@supports (color: oklch(0% 0 0)) { :root { --a: #fff; } } :root { --b: #000; }")

        assert (":root", "@supports (color: oklch(0% 0 0))", {"--a": "#fff"}) in blocks
        assert (":root", "", {"--b": "#000"}) in blocks

    def test_var_chain_and_fallback_resolve(self):
        decls = {"--a": "var(--b)", "--b": "#ABCDEF", "--c": "var(--missing, #000000)"}

        assert contrast.resolve_colour("--a", decls) == "#abcdef"
        assert contrast.resolve_colour("--c", decls) == "#000000"
        assert contrast.resolve_colour("--loop", {"--loop": "var(--loop)"}) is None

    def test_real_themes_all_meet_aa(self):
        lines, failures = contrast.check_status_themes()

        assert len(lines) >= len(contrast.THEMES) * (1 + len(contrast.STATUS_SEMANTICS))
        assert not failures, "; ".join(failures)

    def test_every_status_block_belongs_to_a_modelled_theme(self):
        assert contrast.unmodelled_status_blocks() == []

    def test_a_block_outside_every_modelled_theme_is_not_covered(self):
        modelled = contrast.THEMES[0]
        blocks = contrast.parse_blocks('[data-theme="new"] { --color-error: #fff; }')
        selector, at, _ = blocks[0]

        assert not any(contrast._layer_applies((selector, at), layer) for layer in modelled.layers)


class TestHoverPair:
    """#19953: a declared -solid-hover fill keeps AA under the on-status text and differs from rest."""

    CSS = """
    [data-theme="fx"] {
      --color-error-solid: #dc2626;
      --color-error-solid-hover: %s;
      --text-on-error: #ffffff;
    }
    """

    def _run(self, tmp_path, hover):
        path = tmp_path / "fx.css"
        path.write_text(self.CSS % hover, encoding="utf-8")
        theme = contrast.ThemeSpec("fx", [(path, '[data-theme="fx"]', "")])
        return contrast.check_status_themes([theme])

    def test_darker_hover_passes(self, tmp_path):
        lines, failures = self._run(tmp_path, "#b91c1c")

        assert not [f for f in failures if "hover" in f]
        assert any("on --color-error-solid-hover #b91c1c" in line and "ok" in line for line in lines)

    def test_hover_equal_to_rest_is_reported(self, tmp_path):
        _, failures = self._run(tmp_path, "#dc2626")

        assert any("gives no feedback" in f for f in failures)

    def test_hover_below_aa_is_reported(self, tmp_path):
        _, failures = self._run(tmp_path, "#ef4444")

        assert any("--color-error-solid-hover = 3.76:1 < 4.5" in f for f in failures)

    def test_slm_declares_a_distinct_passing_error_hover(self):
        slm = next(t for t in contrast.THEMES if t.name.startswith("slm"))
        decls = contrast.theme_declarations(slm)

        hover = contrast.resolve_colour("--color-error-solid-hover", decls)
        assert hover and hover != contrast.resolve_colour("--color-error-solid", decls)
        assert contrast.contrast_ratio(contrast.resolve_colour("--text-on-error", decls), hover) >= 4.5


class TestErrorWords:
    """#23967: error words read on every surface of every theme of both apps, not only on the page background."""

    SURFACES = " ".join(f"{name}: #ffffff;" for name in contrast.ERROR_SURFACES)
    PILL = "--bad-bg: #000000; --bad-fg: #ffffff; --color-error: #ef4444;"
    FILLS = "--color-success: #10b981; --color-warning: #f59e0b; --color-info: #3b82f6;"
    WORDS = " ".join(f"--{status}-bg: #ffffff; --{status}-fg: #1f2937;" for status in contrast.STATUS_WORDS)
    TEXT = " ".join(f"{name}: #1f2937;" for name in contrast._BODY_TEXT_TOKENS)

    def _failures(self, tmp_path, declarations):
        path = tmp_path / "fx.css"
        fixture = f"{self.TEXT} {self.PILL} {self.FILLS} {self.SURFACES} {self.WORDS} {declarations}"
        path.write_text(f":root {{ {fixture} }}", encoding="utf-8")
        return contrast.check_error_text([contrast.ThemeSpec("fx", [(path, ":root", "")])])[1]

    def test_the_readable_colour_passes(self, tmp_path):
        assert self._failures(tmp_path, "--alert-text: #9a3412;") == []

    def test_the_status_red_fails_on_every_surface(self, tmp_path):
        failures = self._failures(tmp_path, "--alert-text: #ef4444;")

        assert len(failures) == 2 * len(contrast.ERROR_SURFACES)
        assert "fx: --alert-text on --bg-primary = 3.76:1 < 4.5" in failures

    def test_a_colour_that_reads_only_without_the_red_tint_fails(self, tmp_path):
        failures = self._failures(tmp_path, "--alert-text: #dc2626;")

        assert failures and all("error tint" in f for f in failures)

    def test_one_dark_surface_is_enough_to_fail(self, tmp_path):
        failures = self._failures(tmp_path, "--alert-text: #9a3412; --bg-card: #1e293b;")

        assert any("--bg-card = " in f for f in failures)

    @pytest.mark.parametrize("status", contrast.STATUS_WORDS)
    def test_a_status_word_must_read_outside_its_pill_too(self, tmp_path, status):
        """#24014: light on its own dark pill, and lost on the white page around it."""
        words = f"--alert-text: #9a3412; --{status}-bg: #111827; --{status}-fg: #d1fae5;"

        failures = self._failures(tmp_path, words)

        assert len(failures) == 2 * len(contrast.ERROR_SURFACES)
        assert all(f.startswith(f"fx: --{status}-fg on --bg-") for f in failures)

    def test_a_status_word_that_reads_only_without_its_tint_fails(self, tmp_path):
        """#24016: 5.0:1 on white, and under 4.5:1 on the same green at 20 %."""
        failures = self._failures(tmp_path, "--alert-text: #9a3412; --ok-fg: #15803d;")

        assert failures and all("success tint" in f for f in failures)

    @pytest.mark.parametrize("name", contrast._BODY_TEXT_TOKENS)
    def test_text_must_read_on_the_second_surface_too(self, tmp_path, name):
        """#24014: quiet text that reads on the page and not on the panel inside it."""
        quiet = f"--alert-text: #9a3412; --bg-tertiary: #e5e7eb; {name}: #6b7280;"

        assert self._failures(tmp_path, quiet) == [f"fx: {name} on --bg-tertiary = 3.90:1 < 4.5"]

    def test_a_status_pair_a_theme_does_not_repaint_is_reported(self, tmp_path):
        failures = self._failures(tmp_path, "--alert-text: #9a3412; --info-fg: var(--nowhere);")

        assert any("cannot evaluate --info-fg on --info-bg" in f for f in failures)

    def test_words_on_the_dark_bar_have_a_colour_of_their_own(self, tmp_path):
        bar = "--alert-text: #9a3412; --slm-bar: #0b2e2b;"

        assert any("cannot evaluate --slm-bar-alert" in f for f in self._failures(tmp_path, bar))
        assert any(
            "cannot evaluate --slm-bar-ok" in f for f in self._failures(tmp_path, f"{bar} --slm-bar-alert: #f5a48c;")
        )
        words = "--slm-bar-alert: #f5a48c; --slm-bar-ok: #8ee0b2; --slm-bar-warn: #f2cf7a;"
        assert self._failures(tmp_path, f"{bar} {words}") == []

    def test_a_missing_token_fails_rather_than_passing_silently(self, tmp_path):
        assert any("cannot evaluate --alert-text" in f for f in self._failures(tmp_path, ""))

    def test_every_theme_of_both_apps_passes(self):
        lines, failures = contrast.check_error_text()

        assert not failures, "; ".join(failures)
        assert len(lines) == len(contrast.TEXT_THEMES)

    def test_every_block_that_paints_a_surface_is_measured(self):
        """A theme with its own page background and no entry in TEXT_THEMES would escape the check."""
        layers = [layer for theme in contrast.TEXT_THEMES for layer in theme.layers]
        escaped = [
            f"{path.name}: {selector} {at}"
            for path in contrast._SCANNED_FILES
            for selector, at, body in contrast.parse_blocks(path.read_text(encoding="utf-8"))
            if {"--bg", "--bg-primary"} & set(body)
            and not any(layer[0] == path and contrast._layer_applies((selector, at), layer) for layer in layers)
        ]
        # The same surfaces as the default :root, for a light system before a theme is set.
        assert escaped == ["light.css: :root:not([data-theme]) @media (prefers-color-scheme: light)"]
