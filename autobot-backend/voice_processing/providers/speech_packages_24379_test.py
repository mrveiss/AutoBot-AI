# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#24379: the Generic and Sphinx providers with the declared library, without it, and without pocketsphinx."""

import sys
from importlib.util import find_spec
from unittest.mock import MagicMock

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


@pytest.mark.asyncio
async def test_without_pocketsphinx_sphinx_says_the_install_does_not_bring_it(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "pocketsphinx", None)

    with pytest.raises(ProviderUnavailable, match="pocketsphinx is not installed, and the install does not bring it"):
        await SphinxProvider().transcribe(str(tmp_path / "a.wav"), "en")


def test_a_pocketsphinx_that_is_installed_but_fails_is_not_called_uninstalled(monkeypatch):
    import speech_recognition as sr

    monkeypatch.setattr("voice_processing.speech_recognition.find_spec", lambda name: object())
    engine = SphinxProvider().engine
    monkeypatch.setattr(engine.recognizer, "recognize_sphinx", MagicMock(side_effect=sr.RequestError("no model")))

    with pytest.raises(ProviderUnavailable, match="installed but could not run"):
        engine._try_sphinx_recognition(sr.AudioData(bytes(3200), 16000, 2), required=True)
