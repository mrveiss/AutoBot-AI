# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24379: the Generic and Sphinx providers with the declared library, without it, and without pocketsphinx."""

import sys
from importlib.util import find_spec

import pytest

from voice_processing.providers import ProviderUnavailable
from voice_processing.providers.generic_provider import GenericProvider
from voice_processing.providers.sphinx_provider import SphinxProvider


def test_the_declared_library_creates_both_providers():
    """CI installs it from requirements-ci, so this runs against the real library."""
    generic, sphinx = GenericProvider(), SphinxProvider()

    assert generic.is_available()
    assert sphinx.is_available() is (find_spec("pocketsphinx") is not None)
    assert generic.engine.use_google and not sphinx.engine.use_google


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [GenericProvider, SphinxProvider])
async def test_without_the_library_a_provider_is_created_and_not_available(monkeypatch, tmp_path, provider_class):
    monkeypatch.setitem(sys.modules, "speech_recognition", None)
    provider = provider_class()

    assert not provider.is_available()
    with pytest.raises(ProviderUnavailable):
        await provider.transcribe(str(tmp_path / "a.wav"), "en")


def test_without_pocketsphinx_the_message_says_the_install_does_not_bring_it(monkeypatch):
    import speech_recognition as sr

    monkeypatch.setitem(sys.modules, "pocketsphinx", None)
    silence = sr.AudioData(bytes(3200), 16000, 2)

    with pytest.raises(ProviderUnavailable, match="the install does not bring it"):
        SphinxProvider().engine._try_sphinx_recognition(silence, required=True)
