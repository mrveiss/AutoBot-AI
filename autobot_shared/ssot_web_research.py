# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The web-research settings group (#22346), split out of ``ssot_config.py``.

``ssot_config.py`` is over the file-size ceiling and may not grow. The fetch bounds, the research budget
and the third-party reader/search settings are declared here, in two classes because they have two access paths:

- ``WebResearchLimitSettings``: ``config.misc.<name>`` -- the ``web_fetch_*`` fetch bounds, the link pipeline's
  download cap and the ``research_*`` budget of a ``/research`` run. ``MiscConfig`` inherits it.
- ``ThirdPartyReachSettings``: ``config.feature.<name>`` -- the third-party reader and search services (#21850).
  They receive every URL and search query a fast path sends them, so they are opt-in:
  ``third_party_fast_paths_enabled`` defaults to off, and a user turns it on in the web research settings. The
  two base URLs are the only place the destinations are named. ``FeatureConfig`` inherits it.
"""

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from autobot_shared.env_registry_agent_tools import THIRD_PARTY_URL_DEFAULTS
from autobot_shared.ssot_paths import ssot_env_file


class WebResearchLimitSettings(BaseSettings):
    """How much of the web one fetch, one link and one research run may take."""

    model_config = SettingsConfigDict(env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore")

    web_fetch_cache_ttl: str = Field(default="", alias="AUTOBOT_WEB_FETCH_CACHE_TTL")
    web_fetch_max_bytes: int = Field(default=0, alias="AUTOBOT_WEB_FETCH_MAX_BYTES")
    # #13019: bounds redirect-hop count for the pinned-redirect SSRF fetch path
    # shared by web_fetch/fetcher.py and media/link/pipeline.py.
    web_fetch_max_redirects: int = Field(default=0, alias="AUTOBOT_WEB_FETCH_MAX_REDIRECTS")
    # #13021: caps media/link/pipeline.py's BeautifulSoup fallback fetch body
    # size (streamed/enforced during read, not post-hoc) — distinct from the
    # generic web_fetch_max_bytes cap above since this pipeline's fallback is
    # a smaller, dedicated 1 MB HTML-download bound.
    link_pipeline_max_content_bytes: int = Field(default=1_000_000, alias="AUTOBOT_LINK_PIPELINE_MAX_CONTENT_BYTES")
    # #11834: restore pre-#7437 defaults — checkpoints were enabled by default
    # ("true") with a 300s timeout; False/0 silently disabled HITL checkpoints.
    research_checkpoints_enabled: bool = Field(default=True, alias="AUTOBOT_RESEARCH_CHECKPOINTS_ENABLED")
    research_checkpoint_timeout: int = Field(default=300, alias="AUTOBOT_RESEARCH_CHECKPOINT_TIMEOUT")
    # #12622: ResearchOrchestrator (/research) budget bounds — hard caps so a
    # single request can never cascade into an unbounded fetch/LLM-call chain.
    research_max_sources: int = Field(default=5, alias="AUTOBOT_RESEARCH_MAX_SOURCES")
    research_max_content_chars: int = Field(default=8000, alias="AUTOBOT_RESEARCH_MAX_CONTENT_CHARS")
    research_fetch_timeout_seconds: float = Field(default=15.0, alias="AUTOBOT_RESEARCH_FETCH_TIMEOUT_SECONDS")
    # Quarantine collection name (design doc §5/§9): web-research facts land
    # here, invisible to general chat/RAG, until Phase 1's promotion gate.
    research_quarantine_collection: str = Field(default="research", alias="AUTOBOT_RESEARCH_QUARANTINE_COLLECTION")
    # #12623: N-source corroboration + promotion gate. Every tunable number is
    # a config field (never a literal in services/claim_verifier.py or
    # services/research/orchestrator.py). K = minimum independent agreeing
    # sources before a claim can ever be marked verified — single-source
    # claims are never promoted regardless of confidence (design §9 Phase 1).
    research_corroboration_min_sources: int = Field(default=2, alias="AUTOBOT_RESEARCH_CORROBORATION_MIN_SOURCES")
    # Confidence assigned when exactly K independent sources agree.
    research_corroboration_confidence_base: float = Field(
        default=0.75, alias="AUTOBOT_RESEARCH_CORROBORATION_CONFIDENCE_BASE"
    )
    # Confidence increment per additional agreeing independent source beyond K.
    research_corroboration_confidence_per_source: float = Field(
        default=0.05, alias="AUTOBOT_RESEARCH_CORROBORATION_CONFIDENCE_PER_SOURCE"
    )
    # Hard cap so confidence never reaches false certainty (1.0).
    research_corroboration_confidence_cap: float = Field(
        default=0.95, alias="AUTOBOT_RESEARCH_CORROBORATION_CONFIDENCE_CAP"
    )
    # Minimum corroboration confidence required to promote a fact out of quarantine.
    research_promotion_confidence_threshold: float = Field(
        default=0.75, alias="AUTOBOT_RESEARCH_PROMOTION_CONFIDENCE_THRESHOLD"
    )
    # Collection metadata value written on promoted facts (must differ from
    # ``research_quarantine_collection`` so the chat-RAG ``$ne`` filter admits it).
    research_promoted_collection: str = Field(default="general", alias="AUTOBOT_RESEARCH_PROMOTED_COLLECTION")
    # How many candidate corroborating facts to retrieve per material claim.
    research_corroboration_search_top_k: int = Field(default=5, alias="AUTOBOT_RESEARCH_CORROBORATION_SEARCH_TOP_K")
    # Timeout for the adversarial agreement-classification LLM call.
    research_corroboration_classify_timeout_seconds: float = Field(
        default=20.0, alias="AUTOBOT_RESEARCH_CORROBORATION_CLASSIFY_TIMEOUT_SECONDS"
    )
    # #12624: Planner loop (decompose / skip-known / prune / saturation stop).
    # Every bound below is enforced by the loop's own control flow, not merely
    # consulted (design: a mis-scored branch or a garbage LLM response must
    # never cause unbounded iteration/spend).
    # Hard round cap — the backstop that terminates the loop even if
    # plateau detection never fires (e.g. every branch keeps scoring high).
    research_planner_max_rounds: int = Field(default=5, alias="AUTOBOT_RESEARCH_PLANNER_MAX_ROUNDS")
    # Branch-count limit: max sub-questions the LLM decomposition may return
    # per round (also the fallback-safe truncation point for a garbage/over-long
    # LLM response).
    research_planner_max_subquestions_per_round: int = Field(
        default=4, alias="AUTOBOT_RESEARCH_PLANNER_MAX_SUBQUESTIONS_PER_ROUND"
    )
    # Expected-value threshold below which a decomposed sub-question is pruned
    # before spending a search on it (design §4.3).
    research_planner_prune_threshold: float = Field(default=0.3, alias="AUTOBOT_RESEARCH_PLANNER_PRUNE_THRESHOLD")
    # Skip-known confidence threshold: a sub-question is skipped only when an
    # existing KB fact answers it at >= this confidence. Kept as its own
    # tunable (distinct from the #12623 promotion threshold) because skipping
    # is a correctness risk in the opposite direction from pruning — too low a
    # value lets a wrong/stale fact suppress real re-investigation.
    research_planner_skip_known_confidence_threshold: float = Field(
        default=0.75, alias="AUTOBOT_RESEARCH_PLANNER_SKIP_KNOWN_CONFIDENCE_THRESHOLD"
    )
    # Saturation/plateau: consecutive no-new-fact rounds required to stop early.
    research_planner_plateau_window: int = Field(default=2, alias="AUTOBOT_RESEARCH_PLANNER_PLATEAU_WINDOW")
    # Total search/fetch budget for one /research run across ALL rounds — the
    # hard ceiling that bounds real spend regardless of round/branch counts.
    research_planner_max_total_sources: int = Field(default=15, alias="AUTOBOT_RESEARCH_PLANNER_MAX_TOTAL_SOURCES")
    # Timeout for the decomposition LLM call.
    research_planner_decompose_timeout_seconds: float = Field(
        default=20.0, alias="AUTOBOT_RESEARCH_PLANNER_DECOMPOSE_TIMEOUT_SECONDS"
    )


class ThirdPartyReachSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ssot_env_file(), env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Default for the user-visible opt-in. Off: no URL or query leaves for a third party unasked.
    third_party_fast_paths_enabled: bool = Field(default=False, alias="AUTOBOT_THIRD_PARTY_FAST_PATHS_ENABLED")

    # Third-party reader service: GET <base><page url> returns the page as markdown.
    third_party_reader_base_url: str = Field(
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_READER_BASE_URL"],
        alias="AUTOBOT_THIRD_PARTY_READER_BASE_URL",
    )

    # Third-party search service: GET <base><url-encoded query> returns search results.
    third_party_search_base_url: str = Field(
        default=THIRD_PARTY_URL_DEFAULTS["AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL"],
        alias="AUTOBOT_THIRD_PARTY_SEARCH_BASE_URL",
    )

    @field_validator("third_party_reader_base_url", "third_party_search_base_url")
    @classmethod
    def _end_with_slash(cls, value: str, info: ValidationInfo) -> str:
        """Consumers append the page URL or query to the base, so a base without ``/`` names another host.

        A base that already carries a query string (``?q=``) is a prefix the value is appended to; it is left as is.
        A fragment (``#``) would swallow whatever is appended, so it is refused; the message names the variable only.
        """
        if "#" in value:
            raise ValueError(f"AUTOBOT_{str(info.field_name).upper()} must not contain a fragment (#)")
        return value if value.endswith("/") or "?" in value else value + "/"
