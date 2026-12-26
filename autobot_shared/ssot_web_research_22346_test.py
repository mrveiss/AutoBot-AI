# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The web-research settings have one group, and every access path they had before it (#22346)."""

from __future__ import annotations

import pytest

from autobot_shared.ssot_company_os_flags import CompanyOsFeatureFlags
from autobot_shared.ssot_config import FeatureConfig, MiscConfig
from autobot_shared.ssot_web_research import ThirdPartyReachSettings, WebResearchLimitSettings

#: Written out, not derived from the group: a field that left it, or was renamed in it, must fail here.
_MISC_FIELDS = frozenset(
    {
        "web_fetch_cache_ttl",
        "web_fetch_max_bytes",
        "web_fetch_max_redirects",
        "link_pipeline_max_content_bytes",
        "research_checkpoints_enabled",
        "research_checkpoint_timeout",
        "research_max_sources",
        "research_max_content_chars",
        "research_fetch_timeout_seconds",
        "research_quarantine_collection",
        "research_corroboration_min_sources",
        "research_corroboration_confidence_base",
        "research_corroboration_confidence_per_source",
        "research_corroboration_confidence_cap",
        "research_promotion_confidence_threshold",
        "research_promoted_collection",
        "research_corroboration_search_top_k",
        "research_corroboration_classify_timeout_seconds",
        "research_planner_max_rounds",
        "research_planner_max_subquestions_per_round",
        "research_planner_prune_threshold",
        "research_planner_skip_known_confidence_threshold",
        "research_planner_plateau_window",
        "research_planner_max_total_sources",
        "research_planner_decompose_timeout_seconds",
    }
)
_FEATURE_FIELDS = frozenset(
    {"third_party_fast_paths_enabled", "third_party_reader_base_url", "third_party_search_base_url"}
)


def test_the_group_owns_exactly_these_settings() -> None:
    assert set(WebResearchLimitSettings.model_fields) == _MISC_FIELDS
    assert set(ThirdPartyReachSettings.model_fields) == _FEATURE_FIELDS


def test_the_company_os_flags_no_longer_carry_the_third_party_reach_settings() -> None:
    assert not issubclass(CompanyOsFeatureFlags, ThirdPartyReachSettings)
    assert not _FEATURE_FIELDS & set(CompanyOsFeatureFlags.model_fields)
    assert issubclass(FeatureConfig, ThirdPartyReachSettings)


def test_every_access_path_is_where_it_was() -> None:
    """``config.misc.<name>`` and ``config.feature.<name>``, and neither group grew the other's names."""
    assert _MISC_FIELDS <= set(MiscConfig.model_fields)
    assert _FEATURE_FIELDS <= set(FeatureConfig.model_fields)
    assert not _MISC_FIELDS & set(FeatureConfig.model_fields)
    assert not _FEATURE_FIELDS & set(MiscConfig.model_fields)


@pytest.mark.parametrize(
    ("group", "variable", "name", "value"),
    [
        (MiscConfig, "AUTOBOT_WEB_FETCH_MAX_REDIRECTS", "web_fetch_max_redirects", 7),
        (MiscConfig, "AUTOBOT_RESEARCH_MAX_SOURCES", "research_max_sources", 9),
        (FeatureConfig, "AUTOBOT_THIRD_PARTY_FAST_PATHS_ENABLED", "third_party_fast_paths_enabled", True),
    ],
)
def test_the_environment_still_reaches_the_access_path(monkeypatch, group, variable, name, value) -> None:
    monkeypatch.setenv(variable, str(value))
    assert getattr(group(_env_file=None), name) == value


def test_a_refused_third_party_url_is_still_not_echoed() -> None:
    """``hide_input_in_errors`` came with the settings and must survive the change of base."""
    assert FeatureConfig.model_config["hide_input_in_errors"] is True
