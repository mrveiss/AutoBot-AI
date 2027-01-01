# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Speech Provider Registry

Language-keyed speech provider system for multi-language transcription.
Part of Issue #9044 (MVA-2154 parent).
"""

import asyncio
from abc import ABC, abstractmethod
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from typing import Callable, Dict, Iterator, List, Optional

from autobot_shared.http_client_manager import checked_before_send
from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import ModelIntegrityError
from voice_processing.providers.unnamed_language import SPEECH_LANGUAGE_SETTING, configured_speech_language

logger = get_logger(__name__)

#: The routing key for audio whose language identification stayed below its confidence threshold (#22302):
#: providers registered under it take no language hint and let the model detect the language itself.
AUTO_LANGUAGE = "auto"


@dataclass
class TranscriptSegment:
    """Transcription segment with timing information."""

    text: str
    start_time: float
    end_time: float
    confidence: float
    language: Optional[str] = None
    speaker: Optional[str] = None
    #: ``[{"word", "start", "end"}]`` when the engine times words; never invented (#23662).
    words: Optional[List[dict]] = None


class SpeechProvider(ABC):
    """Base interface for speech recognition providers."""

    @abstractmethod
    async def transcribe(self, audio_path: str, language: Optional[str] = None) -> List[TranscriptSegment]:
        """Transcribe audio file to segments.

        Args:
            audio_path: Path to audio file
            language: Optional language hint (BCP-47 code like 'lv', 'en')

        Returns:
            List of transcript segments with timing
        """

    #: True when the audio leaves this host (cloud ASR, Tilde, recognize_google). Such a provider is
    #: in a chain only while the user has chosen it (:meth:`SpeechProviderRegistry.declare_opt_in`).
    is_external: bool = False

    #: The longest audio, in seconds, one call takes; None when a whole file of any length may be sent.
    max_audio_seconds: Optional[float] = None
    #: True when it detects the language of audio sent without one, so AUTO_LANGUAGE may be given to it (#24187).
    detects_language: bool = False

    def is_available(self) -> bool:
        """Whether the provider can transcribe right now (default: yes).

        A provider that depends on something loadable (a model, a binary) overrides
        this so :meth:`SpeechProviderRegistry.transcribe_with_fallback` can skip it.
        The chain calls it in a worker thread, so it may block (e.g. a vault key read).
        """
        return True

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Return provider name for logging/debugging."""

    @property
    @abstractmethod
    def supported_languages(self) -> List[str]:
        """Return list of supported language codes."""


#: Errors the fallback loop re-raises instead of trying the next provider: a tampered
#: model must not degrade to a cloud provider, and a programming error is not a
#: provider outage.
_NEVER_FALL_THROUGH = (ModelIntegrityError, TypeError, AttributeError, NameError)


_RAN, _UNAVAILABLE, _RAISED = "ran", "unavailable", "raised"
#: Raised, and the provider may have taken the audio, so it is not sent there a second time.
_TAKEN = "taken"

#: Added to "no provider could transcribe" when no external provider was in the chain.
CHOOSE_CLOUD_HINT = "No cloud provider is selected; one can be chosen in the transcriber settings."


class ProviderFailed(RuntimeError):
    """A provider could not produce a transcript: an HTTP/auth error, timeout, bad output.

    The contract every provider keeps (#17778): RAISE this (or :class:`ProviderUnavailable`)
    on failure and return ``[]`` ONLY for a successful call that found no speech. The
    fallback chain treats a returned ``[]`` as "ran, heard nothing" and stops there, so a
    failure disguised as ``[]`` silently ends the chain with an empty transcript.
    """


class ProviderMayHaveTaken(ProviderFailed):
    """It failed after the provider may have taken the audio: a timeout, or a job that could not be followed."""


class ProviderUnavailable(ProviderFailed):
    """A dependency, binary, credential or API key the provider needs is missing."""


@contextmanager
def failures_as_provider_failed(name: str) -> Iterator[None]:
    """Re-raise any operational error in the body as :class:`ProviderFailed`.

    Typed errors pass through unchanged, as do the programming errors and integrity
    failures the chain must never disguise (``_NEVER_FALL_THROUGH``). The one place
    providers translate failures, so none raises an ad-hoc exception type.
    """
    try:
        yield
    except (ProviderFailed, *_NEVER_FALL_THROUGH):
        raise
    except TimeoutError as exc:
        raise ProviderMayHaveTaken(f"{name} timed out: {type(exc).__name__}") from exc
    except Exception as exc:
        raise ProviderFailed(f"{name} failed: {type(exc).__name__}: {exc}") from exc


#: Why nothing was recognised, as a code a caller or a page can name (#24187).
NOT_CONFIGURED = "not_configured"
LANGUAGE_UNDECIDED = "language_undecided"
LANGUAGE_NOT_SUPPORTED = "language_not_supported"
LANGUAGE_NOT_SET = "language_not_set"
PROVIDER_UNAVAILABLE = "provider_unavailable"
PROVIDER_FAILED = "provider_failed"
ENGINE_FAILED = "engine_failed"


class TranscriptionUnavailableError(RuntimeError):
    """No provider produced a transcript and at least one could not run or raised."""

    def __init__(self, language: str, reasons: List[str], hint: str = "", code: str = ENGINE_FAILED):
        self.language = language
        self.reasons = list(reasons)
        self.code = code
        #: ``[start, end, code]`` of each turn, when a run that went turn by turn recognised none.
        self.unrecognised: List[list] = []
        message = f"No speech provider could transcribe language {language!r}: " + "; ".join(self.reasons)
        super().__init__(f"{message}. {hint}" if hint else message)


@dataclass
class ProviderTranscription:
    """The provider that RAN and produced *segments* (possibly none: no speech)."""

    provider: Optional[SpeechProvider]
    segments: List[TranscriptSegment]


@dataclass
class ExternalSession:
    """The one third party a recording's audio may reach, held across all of its turns (#23662)."""

    provider: Optional[SpeechProvider] = None
    #: Set once single turns are sent: a provider may refuse a whole file and still take short turns.
    by_turn: bool = False
    #: How the turn that did not run ended, once one did not: the rest of the recording is not sent.
    given_up: str = ""

    def refuses(self, candidate: SpeechProvider) -> bool:
        """True for a second external provider, and for any once a turn did not run there."""
        if not candidate.is_external:
            return False
        return bool(self.given_up) or (self.provider is not None and candidate is not self.provider)

    def note(self, candidate: SpeechProvider, status: str) -> None:
        if not candidate.is_external:
            return
        if status != _UNAVAILABLE:
            self.provider = candidate
        if status == _TAKEN:  # also for a whole file: its turns would send the same audio again
            self.given_up = _RAISED
        elif self.by_turn and status != _RAN:
            self.given_up = status


_ONE_READ: ContextVar[Optional[dict]] = ContextVar("speech_choice_read", default=None)


@contextmanager
def one_read() -> Iterator[None]:
    """Within the block, :func:`read_once` reads each key once: one chain sees one choice."""
    token = _ONE_READ.set({})
    try:
        yield
    finally:
        _ONE_READ.reset(token)


def read_once(key: str, read: Callable[[], Optional[str]]) -> Optional[str]:
    """``read()``, remembered for the surrounding :func:`one_read` block when there is one."""
    seen = _ONE_READ.get()
    if seen is None:
        return read()
    if key not in seen:
        seen[key] = read()
    return seen[key]


#: Says whether the external provider now transcribing has been withdrawn; None outside a registry send.
_SENDING: ContextVar[Optional[Callable[[], bool]]] = ContextVar("speech_send_check", default=None)


@contextmanager
def _sending_to(provider: "SpeechProvider", withdrawn) -> Iterator[None]:
    """Within the block, :func:`confirm_still_chosen` asks ``withdrawn(provider)``, the shared HTTP client too."""
    token = _SENDING.set(None if withdrawn is None else partial(withdrawn, provider))
    try:
        with checked_before_send(partial(confirm_still_chosen, provider.provider_name)):
            yield
    finally:
        _SENDING.reset(token)


def confirm_still_chosen(name: str) -> None:
    """Raise when the user no longer chooses the external provider this call was made for (#18233).

    A provider calls it after its last wait, right before audio is sent, and off the event loop: it reads the
    saved choice. This narrows the window; the choice can still change while the audio leaves.
    """
    withdrawn = _SENDING.get()
    if withdrawn is not None and withdrawn():
        raise ProviderFailed(f"{name} is no longer the chosen provider; no audio was sent")


def _failure_status(provider: SpeechProvider, exc: Exception) -> str:
    """A typed dependency failure of a LOCAL provider is unavailability; anything else, an external provider's
    included, counts as an attempt that may have carried the audio."""
    if isinstance(exc, ProviderUnavailable) and not provider.is_external:
        return _UNAVAILABLE
    return _TAKEN if isinstance(exc, ProviderMayHaveTaken) else _RAISED


class SpeechProviderRegistry:
    """Registry for language-keyed speech providers."""

    #: Set by ``registry_init.initialize_providers`` once it has filled this registry (#22302), so its two
    #: callers (the import-time call and the startup lifespan) never register every provider twice. Declared
    #: on the class too, so an autospec'd registry carries it.
    defaults_registered: bool = False

    def __init__(self):
        """Initialize empty provider registry."""
        self._providers: Dict[str, List[SpeechProvider]] = {}
        self._opt_in: Dict[SpeechProvider, Callable[[], bool]] = {}
        self._choice: Optional[Callable[[], Optional[str]]] = None
        self.defaults_registered = False

    @contextmanager
    def all_or_nothing(self) -> Iterator[None]:
        """Undo every registration of the block if it raises, so a retry registers each provider once (#23504)."""
        providers = {language: list(chain) for language, chain in self._providers.items()}
        opt_in = dict(self._opt_in)
        try:
            yield
        except BaseException:
            self._providers, self._opt_in = providers, opt_in
            raise

    def declare_opt_in(self, provider: SpeechProvider, chosen: Callable[[], bool]) -> None:
        """Say how to tell whether the user has chosen an external *provider* (#18233).

        Asked at each call, so a choice made after startup takes effect in this process without a restart.
        An external provider with no such declaration is never in a chain.
        """
        self._opt_in[provider] = chosen

    def declare_choice(self, choice: Callable[[], Optional[str]]) -> None:
        """Say how to read what was chosen: None (not configured), "local" or a provider id (#24187)."""
        self._choice = choice

    def _external_choice(self) -> Optional[str]:
        """The chosen external provider's id; None for this server or without a declared choice. BLOCKING."""
        chosen = self._choice() if self._choice else None
        return None if chosen == "local" else chosen

    def external_provider_chosen(self) -> bool:
        """True while an external provider is the choice. BLOCKING: reads the saved choice."""
        return self._external_choice() is not None

    def _language_to_send(self) -> str:
        """For audio nobody could name: AUTO_LANGUAGE where it is taken, else the one set for speech. BLOCKING.

        Only an external choice without a provider that detects the language changes it (#24187).
        """
        with one_read():
            if self._external_choice() is None or self._chain(AUTO_LANGUAGE):
                return AUTO_LANGUAGE
            if configured := configured_speech_language():
                return configured
            missing = f"set {SPEECH_LANGUAGE_SETTING}"
            raise TranscriptionUnavailableError(AUTO_LANGUAGE, [missing], code=LANGUAGE_NOT_SET)

    def _chain(self, language: str) -> List[tuple]:
        """The registered ``(provider, priority)`` pairs that may be used now.

        Owner ruling of 2026-10-30/31: audio reaches an external provider only when the user chose it. With a
        declared choice (#24187), nothing runs while recognition is not configured, and a chosen external
        provider has no local engine behind it: nothing it cannot do is done on this server instead.
        """
        with one_read():
            chosen = self._choice() if self._choice else None
            if self._choice and chosen is None:
                return []
            external = self._choice is not None and chosen != "local"
            allowed = [
                (p, priority)
                for p, priority in self._providers.get(language, [])
                if (not p.is_external or (p in self._opt_in and self._opt_in[p]())) and (not external or p.is_external)
            ]
        # The provider the user chose is tried first, whatever it was registered at (stable otherwise).
        return sorted(allowed, key=lambda pair: not pair[0].is_external)

    def _withdrawn(self, provider: SpeechProvider) -> bool:
        """True when an external *provider* is no longer the user's choice. BLOCKING: reads the saved choice."""
        if not provider.is_external:
            return False
        chosen = self._opt_in.get(provider)
        return chosen is None or not chosen()

    def register(self, language: str, provider: SpeechProvider, priority: int = 0):
        """Register a provider for a language.

        Args:
            language: BCP-47 language code (e.g., 'lv', 'en')
            provider: Speech provider instance
            priority: Higher priority providers tried first (default 0)
        """
        if language not in self._providers:
            self._providers[language] = []

        # Insert by priority (higher first)
        providers = self._providers[language]
        insert_idx = 0
        for i, (p, prio) in enumerate(providers):
            if priority > prio:
                insert_idx = i
                break
            insert_idx = i + 1

        providers.insert(insert_idx, (provider, priority))
        logger.info(f"Registered {provider.provider_name} for language '{language}' " f"with priority {priority}")

    def get_provider(self, language: str) -> Optional[SpeechProvider]:
        """Get highest-priority provider for a language.

        Args:
            language: BCP-47 language code

        Returns:
            Provider instance or None if no provider registered
        """
        providers = self._chain(language)
        if not providers:
            logger.warning(f"No provider registered for language: {language}")
            return None

        # Return highest priority (first in list)
        provider, priority = providers[0]
        logger.debug(f"Selected {provider.provider_name} for language '{language}' " f"(priority {priority})")
        return provider

    def get_all_providers(self, language: str) -> List[SpeechProvider]:
        """Get all providers for a language, ordered by priority.

        Args:
            language: BCP-47 language code

        Returns:
            List of provider instances (highest priority first)
        """
        return [p for p, _ in self._chain(language)]

    async def transcribe_with_fallback(
        self, audio_path: str, language: str, session: Optional[ExternalSession] = None
    ) -> ProviderTranscription:
        """Transcribe with the first provider that RUNS for *language* (#17778, #17781, #18233).

        Fall through ONLY when a provider is unavailable or raised; the first provider that ran ends
        the chain, an empty result (no speech) included, so the same audio is never replayed. The chain holds
        the engines on this server, or only the external provider the user chose (#24187): neither kind takes
        over from the other, and audio never reaches a second third party.

        Returns ``ProviderTranscription(provider, segments)``; ``provider`` is the one that ran
        (segments may be empty: a genuine empty transcript).

        Raises:
            ValueError: no provider is registered for *language*.
            TranscriptionUnavailableError: nothing ran; carries every reason.
            ModelIntegrityError, TypeError, AttributeError, NameError: propagated at once,
                never disguised as a provider failure.
        """
        if not self._providers.get(language) and not self._choice:
            raise ValueError(f"No speech provider available for language: {language}")
        if language == AUTO_LANGUAGE:
            language = await asyncio.to_thread(self._language_to_send)
        providers = await asyncio.to_thread(self.get_all_providers, language)  # reads the saved choice
        reasons: List[str] = []
        external_attempted = False
        statuses: List[str] = []
        for provider in providers:
            second = external_attempted or (session is not None and session.refuses(provider))
            if provider.is_external and second:
                reasons.append(f"{provider.provider_name}: external fallthrough refused")
                if session is not None and session.given_up:
                    statuses.append(session.given_up)  # marked like the turn that did not run
                continue
            status, segments = await self._attempt(provider, audio_path, language, reasons, self._withdrawn)
            statuses.append(status)
            if session is not None:
                session.note(provider, status)
            if status == _RAN:
                return ProviderTranscription(provider, segments)
            external_attempted = external_attempted or provider.is_external
        if not providers and self._choice:  # nothing is chosen, or the choice cannot take this audio (#24187)
            raise await asyncio.to_thread(self._nothing_runs, language)
        external = any(p.is_external for p in providers)
        code = ENGINE_FAILED
        if external and self._choice:  # refused after an earlier failure counts as failed
            code = PROVIDER_UNAVAILABLE if statuses and set(statuses) == {_UNAVAILABLE} else PROVIDER_FAILED
        hint = "" if external or self._choice else CHOOSE_CLOUD_HINT
        reasons = reasons or ["no local speech engine for this language"]
        raise TranscriptionUnavailableError(language, reasons, hint, code)

    def _nothing_runs(self, language: str) -> TranscriptionUnavailableError:
        """Why the choice gives *language* no engine at all. BLOCKING: reads the saved choice."""
        with one_read():
            if self._choice and self._choice() is None:
                return TranscriptionUnavailableError(
                    language, ["speech recognition is not configured"], code=NOT_CONFIGURED
                )
            chosen = self._external_choice()
            if chosen is None:
                return TranscriptionUnavailableError(language, ["no local speech provider"])
            if language == AUTO_LANGUAGE or self._chain(language):
                reason, code = "the language is not decided, so nothing is sent to a provider", LANGUAGE_UNDECIDED
            else:
                reason, code = f"{chosen} does not take this language", LANGUAGE_NOT_SUPPORTED
        return TranscriptionUnavailableError(language, [reason], code=code)

    async def transcribe_local(self, audio_path: str, language: str) -> ProviderTranscription:
        """Transcribe on this host only: audio of undecided language never leaves it (#23663).

        The local engines of *language* go first (#18233), then those that take undecided audio. While an external
        provider is chosen there are none: the audio is then not recognised at all (#24187).
        """
        reasons: List[str] = []
        providers = await asyncio.to_thread(self._local_chain, language)
        if not providers and self._choice:
            raise await asyncio.to_thread(self._nothing_runs, language)
        for provider in providers:
            status, segments = await self._attempt(provider, audio_path, language, reasons)
            if status == _RAN:
                return ProviderTranscription(provider, segments)
        raise TranscriptionUnavailableError(language, reasons or ["no local speech provider"])

    def _local_chain(self, language: str) -> List[SpeechProvider]:
        """BLOCKING: each chain reads the saved provider choice."""
        chain = self._chain(language) + self._chain(AUTO_LANGUAGE)
        return [p for p in dict.fromkeys(p for p, _ in chain) if not p.is_external]

    @staticmethod
    async def _attempt(
        provider: SpeechProvider, audio_path: str, language: str, reasons: List[str], withdrawn=None
    ) -> tuple[str, List[TranscriptSegment]]:
        """One attempt as ``(status, segments)``; appends to *reasons* when it could not run or raised."""
        name = provider.provider_name
        # off the loop: a provider may resolve a vault key here, and the first read hydrates it (#22628)
        if not await asyncio.to_thread(provider.is_available):
            logger.info("Provider %s unavailable; falling through", name)
            reasons.append(f"{name}: unavailable")
            return _UNAVAILABLE, []
        # asked again here: the availability check above takes time
        if withdrawn is not None and await asyncio.to_thread(withdrawn, provider):
            reasons.append(f"{name}: no longer the chosen provider")
            return _UNAVAILABLE, []
        logger.info("Transcribing with %s (lang=%s)", name, language)
        from voice_processing.long_audio import transcribe_within_limit  # loads the audio stack

        try:
            with _sending_to(provider, withdrawn):
                return _RAN, await transcribe_within_limit(provider, audio_path, language)
        except _NEVER_FALL_THROUGH:
            logger.error("Provider %s failed with an error that must not fall through", name, exc_info=True)
            raise
        except Exception as exc:
            logger.warning("Provider %s failed for %r: %s", name, language, exc, exc_info=True)
            reasons.append(f"{name}: {type(exc).__name__}")
            return _failure_status(provider, exc), []

    def languages(self) -> List[str]:
        """Return the language codes that have at least one registered provider."""
        return list(self._providers.keys())


# Global registry instance
_registry = SpeechProviderRegistry()


def get_speech_provider_registry() -> SpeechProviderRegistry:
    """Get global speech provider registry instance."""
    return _registry


def get_speech_provider(language: str) -> Optional[SpeechProvider]:
    """Convenience function to get provider for a language.

    Args:
        language: BCP-47 language code (e.g., 'lv', 'en')

    Returns:
        Provider instance or None if no provider for this language
    """
    return _registry.get_provider(language)
