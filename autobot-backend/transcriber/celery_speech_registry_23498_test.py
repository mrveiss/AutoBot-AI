# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The transcriber's worker entry point fills the speech-provider registry itself (#23498).

The Celery worker never runs the backend lifespan, the one caller that registered the providers, so every
recording it processed failed "No speech provider available for language: auto". Each test starts from a
fresh, empty registry, the state a worker process is in, and no lifespan runs.
"""

from __future__ import annotations

import pytest

import voice_processing.providers as providers
from transcriber import orchestrator
from voice_processing.providers import AUTO_LANGUAGE, SpeechProviderRegistry

# Imported here, not first inside a test: its import-time registration would otherwise fill whichever
# registry a test had patched in, and the explicit call under test would never be the one that ran.
from voice_processing.providers.registry_init import initialize_providers


@pytest.fixture()
def empty_worker_registry(monkeypatch) -> SpeechProviderRegistry:
    """The process-wide registry replaced by an empty one, and no orchestrator built yet."""
    fresh = SpeechProviderRegistry()
    monkeypatch.setattr(providers, "_registry", fresh)
    monkeypatch.setattr(orchestrator, "_orchestrator", None)
    assert fresh.defaults_registered is False
    return fresh


def test_a_worker_registry_starts_empty_so_the_check_below_is_not_vacuous(empty_worker_registry):
    assert empty_worker_registry.get_all_providers(AUTO_LANGUAGE) == []
    assert empty_worker_registry.get_all_providers("en") == []


def test_the_worker_entry_point_registers_providers_for_auto_and_en(empty_worker_registry):
    built = orchestrator.get_transcriber_orchestrator()

    assert built.provider_registry is empty_worker_registry, "the orchestrator routes on the registry it filled"
    assert empty_worker_registry.get_all_providers(AUTO_LANGUAGE), "below-threshold audio has a provider"
    assert empty_worker_registry.get_all_providers("en"), "a decided language has a provider"


def test_in_the_backend_the_lifespan_registers_and_the_orchestrator_adds_nothing(empty_worker_registry):
    """The lifespan's call (``initialize_providers``) comes first there: each provider stays listed once."""
    initialize_providers()
    counts = {code: len(empty_worker_registry.get_all_providers(code)) for code in (AUTO_LANGUAGE, "en", "lv")}
    assert all(counts.values()), f"the lifespan's call registered nothing for one of {sorted(counts)}: {counts}"

    orchestrator.get_transcriber_orchestrator()

    assert {code: len(empty_worker_registry.get_all_providers(code)) for code in counts} == counts
