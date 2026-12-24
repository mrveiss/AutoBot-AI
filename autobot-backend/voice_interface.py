# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Voice Interface - this host's own microphone and speakers.

It captures and plays audio; it loads no speech engine (#23678):
- Speech to text: the captured phrase goes to the speech provider registry.
- Text to speech: the speech client's audio is played; the offline engine is the only fallback.
- ``listen_with_fallback`` / ``speak_with_fallback`` are a deliberate reserve with no caller (#17783).
"""

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

import aiohttp
import yaml

from autobot_shared.async_compat import run_or_schedule
from autobot_shared.config_file_loading import load_config_file
from autobot_shared.generated_file_output import write_atomically
from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import ModelIntegrityError
from autobot_shared.ssot_config import config
from services.offline_speech import get_offline_speech_engine

logger = get_logger(__name__)


class VoiceInterface:
    """Server microphone and speakers, on top of the shared speech pipeline."""

    def __init__(self, config_path: str = "config/config.yaml"):
        """Initialize from the ``voice_interface`` section of the YAML at *config_path*."""
        self.config = self._load_config(config_path)
        self.voice_config = self.config.get("voice_interface", {})

        self.coqui_model = self.voice_config.get("coqui_model", config.coqui_model)
        self.continuous_listening = self.voice_config.get("continuous_listening", False)
        self.push_to_talk_key = self.voice_config.get("push_to_talk_key", None)
        self.preferred_stt = self.voice_config.get("preferred_stt", "")
        if self.preferred_stt == "google":
            logger.warning(
                "voice_interface.preferred_stt: google no longer has an effect. Server microphone audio leaves "
                "this host only for the selected speech provider, or with AUTOBOT_SPEECH_EXTERNAL_FALLTHROUGH on."
            )
        self.preferred_tts = self.voice_config.get("preferred_tts", "pyttsx3")
        self.stt_language = self.voice_config.get("stt_language", "en").split("-")[0].lower()
        self._vosk = None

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

    async def _transcribe_with_vosk(self, audio_path: str) -> str:
        """The local Vosk model, for the user who set ``preferred_stt: vosk``."""
        from voice_processing.providers.vosk_provider import VoskProvider

        if self._vosk is None:
            model_path = self.voice_config.get("vosk_model_path")
            self._vosk = VoskProvider(model_path, self.stt_language)
        segments = await self._vosk.transcribe(audio_path, self.stt_language)
        return " ".join(segment.text for segment in segments).strip()

    async def _transcribe_with_sphinx(self, audio_path: str) -> str:
        """Local Sphinx, the offline half of the generic engine; English only."""
        from voice_processing.providers import ProviderUnavailable
        from voice_processing.providers.sphinx_provider import SphinxProvider

        provider = SphinxProvider()
        if self.stt_language != "en" or not provider.is_available():
            raise ProviderUnavailable("Local Sphinx needs pocketsphinx and English")
        segments = await provider.transcribe(audio_path, self.stt_language)
        return " ".join(segment.text for segment in segments).strip()

    async def _recognize(self, wav: bytes, backends: list) -> Dict[str, Any]:
        """Run *backends* over the captured phrase; the first that runs decides."""
        with tempfile.TemporaryDirectory() as work_dir:
            path = os.path.join(work_dir, "phrase.wav")
            with open(path, "wb") as fh:
                fh.write(wav)
            for name, transcribe in backends:
                try:
                    text = await transcribe(path)
                except ModelIntegrityError:
                    raise  # a tampered model is never answered with another engine
                except Exception as exc:
                    logger.warning("Speech recognition backend %s failed: %s", name, exc)
                    continue
                if not text:
                    return {**self._error("Could not understand audio.", "no_match"), "backend": name}
                return {"status": "success", "text": text, "backend": name}
        return self._error("Speech recognition is not available.")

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
        return await self._recognize(captured, [("registry", self._transcribe_with_registry)])

    def _get_stt_backend_priority(self) -> list:
        """(name, transcribe) pairs, the preferred one first."""
        local = [("vosk", self._transcribe_with_vosk), ("sphinx", self._transcribe_with_sphinx)]
        registry = [("registry", self._transcribe_with_registry)]
        return local[:1] + registry + local[1:] if self.preferred_stt == "vosk" else registry + local

    async def listen_with_fallback(self, timeout: int | None = 5, phrase_time_limit: int | None = 5) -> Dict[str, Any]:
        """Like :meth:`listen_and_convert_to_text`, with the local Vosk and Sphinx engines as further backends."""
        captured = await self._capture(timeout, phrase_time_limit)
        if isinstance(captured, dict):
            return captured
        return await self._recognize(captured, self._get_stt_backend_priority())

    # -- text to speech -------------------------------------------------

    async def _synthesize_with_client(self, text: str) -> bytes | None:
        """Audio from the speech client; None when the worker cannot be reached or fails server-side."""
        from services.tts_client import TTSWorkerUnavailable, get_tts_client

        try:
            return await get_tts_client().synthesize(text)
        except (TTSWorkerUnavailable, OSError, asyncio.TimeoutError, aiohttp.ClientError) as exc:
            logger.warning("TTS worker synthesis failed: %s", exc)
            return None

    @staticmethod
    async def _play(audio: bytes) -> Optional[bool]:
        from media.audio.playback import play_audio

        return await asyncio.to_thread(play_audio, audio)

    async def _speak_offline(self, text: str) -> bool:
        """Say *text* with the offline engine and the configured rate and volume."""
        rate = self.voice_config.get("pyttsx3_rate", 150)
        volume = self.voice_config.get("pyttsx3_volume", 1.0)
        try:
            await asyncio.to_thread(get_offline_speech_engine().speak, text, rate, volume)
        except Exception as exc:
            logger.warning("Offline speech failed: %s", exc)
            return False
        return True

    async def speak_text(self, text: str, audio: bytes | None = None) -> Dict[str, Any]:
        """Play *text* on this host's speakers.

        Args:
            text: What to say.
            audio: The speech client's audio for *text*, when the caller already has it.
        """
        if audio is None:
            audio = await self._synthesize_with_client(text)
        played = await self._play(audio) if audio else False
        if played is None:
            return self._busy()
        if played:
            return self._spoken()
        if await self._speak_offline(text):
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
        """(name, speak) pairs. gTTS is offered only when the user chose it: never an automatic fallback."""
        speakers = {"pyttsx3": self.speak_text, "coqui": self._speak_coqui_tts, "gtts": self._speak_gtts}
        priority_orders = {"coqui": ["coqui", "pyttsx3"], "gtts": ["gtts", "pyttsx3", "coqui"]}
        order = priority_orders.get(self.preferred_tts, ["pyttsx3", "coqui"])
        return [(name, speakers[name]) for name in order]

    async def speak_with_fallback(self, text: str) -> Dict[str, Any]:
        """Speak with the preferred backend, falling back to the others."""
        for name, speak in self._get_tts_backend_priority():
            result = await speak(text)
            if result.get("status") in ("success", "busy"):  # busy: no other engine over the running audio
                return {**result, "backend": name}
        return self._error("All TTS backends failed.")


# Example Usage (for testing)
if __name__ == "__main__":
    # Ensure config.yaml exists for testing
    if not os.path.exists("config/config.yaml"):
        logger.info("config/config.yaml not found. Copying from template for testing.")
        os.makedirs("config", exist_ok=True)
        with open("config/config.yaml.template", "r", encoding="utf-8") as f_template:
            write_atomically(Path("config/config.yaml"), f_template.read())  # never truncates the live config (#18482)

    # Add voice_interface section to config.yaml for testing
    with open("config/config.yaml", "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if "voice_interface" not in cfg:
        cfg["voice_interface"] = {
            "enabled": True,
            "continuous_listening": False,
            "push_to_talk_key": "space",
        }
        write_atomically(Path("config/config.yaml"), yaml.safe_dump(cfg, indent=2))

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
