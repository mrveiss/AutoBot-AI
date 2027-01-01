# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice Interface - this host's own microphone and speakers.

It captures and plays audio; it loads no speech engine (#23678):
- Speech to text: the captured phrase goes to the speech provider registry.
- Text to speech: the chosen speech provider's audio is played; no other engine speaks in its place (#23066).
- ``listen_with_fallback`` / ``speak_with_fallback`` are a deliberate reserve with no caller (#17783).
"""

import asyncio
import os
import tempfile
from typing import Any, Dict, Optional

import aiohttp

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.config_file_loading import load_config_file
from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import ModelIntegrityError
from autobot_shared.ssot_config import config
from config.manager import get_config_manager

logger = get_logger(__name__)


class VoiceInterface:
    """Server microphone and speakers, on top of the shared speech pipeline."""

    def __init__(self, config_path: str | None = None):
        """Initialize from the ``voice_interface`` section of the YAML at *config_path*."""
        # #22639: by default the backend's own config.yaml, the one ConfigManager reads and saves.
        self.config = self._load_config(config_path or str(get_config_manager().base_config_file))
        self.voice_config = self.config.get("voice_interface", {})

        self.coqui_model = self.voice_config.get("coqui_model", config.coqui_model)
        self.continuous_listening = self.voice_config.get("continuous_listening", False)
        self.push_to_talk_key = self.voice_config.get("push_to_talk_key", None)
        self.preferred_stt = self.voice_config.get("preferred_stt", "")
        if self.preferred_stt == "google":
            logger.warning(
                "voice_interface.preferred_stt: google no longer has an effect. Server microphone audio leaves "
                "this host only for the selected speech provider."
            )
        self.preferred_tts = self.voice_config.get("preferred_tts", "pyttsx3")
        from voice_processing.providers import AUTO_LANGUAGE

        # Unset is unnamed, and the registry decides what an unnamed language is sent as (#24187).
        stt = str(self.voice_config.get("stt_language") or "").split("-")[0].strip().lower()
        self.stt_language = stt or AUTO_LANGUAGE

    def _load_config(self, config_path: str) -> dict:
        """Load YAML configuration from file path via the shared loader (#17855).

        Args:
            config_path: Path to configuration file.

        Returns:
            Loaded configuration dictionary (empty when absent or unreadable).
        """
        return load_config_file(config_path, dict, "Voice interface").values

    @staticmethod
    def _error(message: str, status: str = "error") -> Dict[str, Any]:
        """A failed result. Messages are fixed text: detail goes to the log, not to the client."""
        return {"status": status, "message": message}

    @staticmethod
    def _spoken() -> Dict[str, Any]:
        return {"status": "success", "message": "Text spoken successfully."}

    def _busy(self) -> Dict[str, Any]:
        return self._error("Server audio playback is busy.", "busy")

    # -- speech to text -------------------------------------------------

    async def _capture(self, timeout: float | None, phrase_time_limit: float | None) -> bytes | Dict[str, Any]:
        """One phrase from the microphone as WAV bytes, or the error result."""
        from media.audio.microphone import MicrophoneTimeoutError, MicrophoneUnavailableError, capture_phrase_wav

        try:
            return await asyncio.to_thread(capture_phrase_wav, timeout, phrase_time_limit)
        except MicrophoneTimeoutError:
            return self._error("No speech detected within timeout.", "timeout")
        except MicrophoneUnavailableError as exc:
            logger.warning("Server microphone unavailable: %s", exc)
            return self._error(
                "Microphone capture is not available: it needs SpeechRecognition with PyAudio, or sounddevice, "
                "and an input device."
            )

    async def _transcribe_with_registry(self, audio_path: str) -> str:
        """The registry's providers for the configured language, under its external-provider rules."""
        from voice_processing.providers import registry_init  # noqa: F401 -- registers the providers on import
        from voice_processing.providers import get_speech_provider_registry

        outcome = await get_speech_provider_registry().transcribe_with_fallback(audio_path, self.stt_language)
        return " ".join(segment.text for segment in outcome.segments).strip()

    async def _recognize(self, wav: bytes) -> Dict[str, Any]:
        """Transcribe the captured phrase through the registry."""
        with tempfile.TemporaryDirectory() as work_dir:
            path = os.path.join(work_dir, "phrase.wav")
            with open(path, "wb") as fh:
                fh.write(wav)
            try:
                text = await self._transcribe_with_registry(path)
            except ModelIntegrityError:
                raise  # a tampered model is never answered with another engine
            except Exception as exc:
                logger.warning("Speech recognition failed: %s", exc)
                return self._error("Speech recognition is not available.")
        if not text:
            return {**self._error("Could not understand audio.", "no_match"), "backend": "registry"}
        return {"status": "success", "text": text, "backend": "registry"}

    async def listen_and_convert_to_text(
        self, timeout: int | None = 5, phrase_time_limit: int | None = 5
    ) -> Dict[str, Any]:
        """Capture one phrase and transcribe it through the provider registry.

        Args:
            timeout: Seconds to wait for a phrase to start.
            phrase_time_limit: Longest phrase, in seconds.
        """
        captured = await self._capture(timeout, phrase_time_limit)
        if isinstance(captured, dict):
            return captured
        return await self._recognize(captured)

    async def listen_with_fallback(self, timeout: int | None = 5, phrase_time_limit: int | None = 5) -> Dict[str, Any]:
        """:meth:`listen_and_convert_to_text`: the reserve engines are registry providers now (#23689)."""
        return await self.listen_and_convert_to_text(timeout, phrase_time_limit)

    # -- text to speech -------------------------------------------------

    async def _synthesize_with_client(self, text: str) -> bytes | None:
        """Audio from the chosen speech provider (#23066); None when none is chosen or it fails server-side."""
        from services import speech_output
        from services.tts_client import TTSWorkerUnavailable

        try:
            tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
            return await tts.synthesize(text)
        except (TTSWorkerUnavailable, OSError, asyncio.TimeoutError, aiohttp.ClientError) as exc:
            logger.warning("Speech synthesis failed: %s", exc)
            return None

    @staticmethod
    async def _play(audio: bytes) -> Optional[bool]:
        from media.audio.playback import play_audio

        return await asyncio.to_thread(play_audio, audio)

    async def _speak_offline(self, text: str) -> Optional[Dict[str, Any]]:
        """Say *text* on the audio device, with the configured rate and volume, when the offline engine is the
        chosen provider; None when it is not."""
        from services import speech_output
        from services.offline_speech import DEFAULT_RATE
        from services.tts_client import TTSWorkerUnavailable
        from voice_processing.synthesis.offline import OfflineSpeechSynthesis

        try:
            tts = await asyncio.to_thread(speech_output.resolve_tts_provider)
            if not isinstance(tts, OfflineSpeechSynthesis):
                return None
            rate = self.voice_config.get("pyttsx3_rate", DEFAULT_RATE)
            volume = self.voice_config.get("pyttsx3_volume", 1.0)
            await asyncio.to_thread(tts.speak, text, rate, volume)
        except TTSWorkerUnavailable as exc:
            logger.warning("Speech synthesis failed: %s", exc)
            return self._error("Speech output is not available.")
        return self._spoken()

    async def speak_text(self, text: str, audio: bytes | None = None) -> Dict[str, Any]:
        """Play *text* on this host's speakers.

        Args:
            text: What to say.
            audio: The speech provider's audio for *text*, when the caller already has it.
        """
        if audio is None:
            spoken = await self._speak_offline(text)
            if spoken is not None:
                return spoken
            audio = await self._synthesize_with_client(text)
        if not audio:
            return self._error("Speech output is not available.")
        played = await self._play(audio)
        if played is None:
            return self._busy()
        if played:
            return self._spoken()
        return self._error("Text-to-speech playback is not available on this server.")

    async def _speak_reserve(self, engine: str, synthesis) -> Dict[str, Any]:
        """Await one reserve engine's audio and play it."""
        try:
            audio = await synthesis
        except Exception as exc:
            logger.warning("%s synthesis failed: %s", engine, exc)
            return self._error(f"{engine} is not available.")
        played = await self._play(audio)
        if played is None:
            return self._busy()
        if played:
            return self._spoken()
        return self._error("Audio playback is not available on this server.")

    async def _speak_coqui_tts(self, text: str) -> Dict[str, Any]:
        """Neural synthesis on this host."""
        from services.reserve_speech import coqui_wav

        use_gpu = self.voice_config.get("coqui_use_gpu", False)
        return await self._speak_reserve("Coqui TTS", coqui_wav(text, self.coqui_model, use_gpu))

    async def _speak_gtts(self, text: str) -> Dict[str, Any]:
        """Google's online synthesis: the text leaves this host, under the egress policy."""
        from services.reserve_speech import gtts_mp3

        return await self._speak_reserve("gTTS", gtts_mp3(text, self.voice_config.get("gtts_lang", "en")))

    def _get_tts_backend_priority(self) -> list:
        """The one (name, speak) pair: Coqui or gTTS when ``preferred_tts`` names it, else :meth:`speak_text`.

        One engine, never another after it (#23066).
        """
        speakers = {"pyttsx3": self.speak_text, "coqui": self._speak_coqui_tts, "gtts": self._speak_gtts}
        name = self.preferred_tts if self.preferred_tts in ("coqui", "gtts") else "pyttsx3"
        return [(name, speakers[name])]

    async def speak_with_fallback(self, text: str) -> Dict[str, Any]:
        """Like :meth:`speak_text`, with the reserve engine ``preferred_tts`` names instead when it names one."""
        ((name, speak),) = self._get_tts_backend_priority()
        result = await speak(text)
        if result.get("status") in ("success", "busy"):
            return {**result, "backend": name}
        return self._error("All TTS backends failed.")


# Example Usage (for testing)
if __name__ == "__main__":
    # Read-only (#22639): the class reads the real config, so demo defaults stay in memory.
    demo = VoiceInterface()
    if not demo.voice_config:
        demo.voice_config = {"enabled": True, "continuous_listening": False, "push_to_talk_key": "space"}
        demo.push_to_talk_key = "space"

    async def test_voice_interface():
        """Test voice interface with speech recognition and TTS demos.

        #10726: This function is only reachable via `python voice_interface.py` (the
        `if __name__ == "__main__"` guard below). It has ZERO production callers.
        All real VoiceInterface calls are commented out pending a real test fixture;
        the live logger.info lines below serve as breadcrumbs only.
        """
        logger.info("\n--- Testing Speech Recognition (speak into mic) ---")
        # result = await vi.listen_and_convert_to_text()
        # if result["status"] == "success":
        #     logger.info("You said: {result['text']}")
        # else:
        #     logger.info("Speech recognition failed: {result['message']}")

        logger.info("\n--- Testing Text-to-Speech ---")
        # await vi.speak_text("Hello, I am AutoBot. How can I help you today?")

        logger.info("\n--- Testing continuous listening (requires manual stop or external trigger) ---")
        # if vi.continuous_listening:
        #     logger.info("Continuous listening enabled. Say something...")
        #     while True:
        #         text_result = await vi.listen_and_convert_to_text(
        #             timeout=None, phrase_time_limit=None)
        #         if text_result["status"] == "success":
        #             logger.info("Continuous: {text_result['text']}")
        #             if "stop listening" in text_result['text'].lower():
        #                 await vi.speak_text("Stopping continuous listening.")
        #                 break
        #         elif text_result["status"] == "timeout":
        #             logger.info("No speech detected, continuing to listen...")
        #         else:
        #             print(  # noqa: print
        #                 "Error in continuous listening: "
        #                 f"{text_result['message']}"
        #             )
        #         await asyncio.sleep(0.1)  # Small delay to prevent
        #         # busy-waiting

    run_or_schedule(test_voice_interface())
