# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Whisper pipeline tests
# Issue #932: Implement actual audio transcription
# Issue #17778: AudioPipeline was removed; its behavioural tests moved to the seams that survive

"""Unit tests for the one pinned Whisper inference path."""

import io
import os
import shutil
import wave
from unittest.mock import MagicMock, patch

import pytest

from media.audio import container, pipeline, speech_input
from media.audio.decode import UndecodableAudioError
from media.audio.disk_reserve import DecodingLimitError
from media.audio.pipeline import (
    suffix_for_mime,
    transcribe_array,
    transcribe_bytes,
    whisper_device,
    whisper_device_kwargs,
)


class TestSuffixMapping:
    def test_known_mimes(self):
        assert suffix_for_mime("audio/mpeg") == ".mp3"
        assert suffix_for_mime("audio/wav") == ".wav"
        assert suffix_for_mime("audio/ogg") == ".ogg"
        assert suffix_for_mime("audio/flac") == ".flac"
        assert suffix_for_mime("audio/webm") == ".webm"

    def test_unknown_mime_defaults_to_wav(self):
        assert suffix_for_mime("audio/unknown") == ".wav"
        assert suffix_for_mime("") == ".wav"


def _wav_clip() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(bytes(3200))
    return buffer.getvalue()


_WAV = _wav_clip()


class TestTranscribeBytes:
    def test_the_model_is_handed_samples_and_the_temp_file_is_gone(self, monkeypatch):
        """Asserts the temp file is GONE, not that `os.unlink` was called once (#17780)."""
        read = []
        original = pipeline.pcm_for_model
        monkeypatch.setattr(pipeline, "pcm_for_model", lambda path, **kw: read.append(path) or original(path, **kw))
        pipe = MagicMock(return_value={"text": " hello world ", "language": "en", "chunks": []})

        result = transcribe_bytes(pipe, _WAV, mime="audio/wav")

        assert (result.text, result.language) == ("hello world", "en")
        (inputs,) = pipe.call_args.args
        assert inputs["sampling_rate"] == 16000 and len(inputs["raw"]) == 1600
        assert len(read) == 1 and read[0].endswith(".wav") and not os.path.exists(read[0])

    def test_bytes_that_are_no_container_never_reach_the_model(self):
        pipe = MagicMock()
        with pytest.raises(UndecodableAudioError):
            transcribe_bytes(pipe, b"#EXTM3U\n#EXT-X-VERSION:3\n", mime="audio/webm")
        pipe.assert_not_called()

    def test_non_dict_output_is_empty_unknown(self):
        result = transcribe_bytes(MagicMock(return_value="not a dict"), _WAV, mime="audio/wav")
        assert result.text == ""
        assert result.language == "unknown"

    def test_language_hint_is_passed_only_when_set(self):
        pipe = MagicMock(return_value={"text": "x"})
        transcribe_bytes(pipe, _WAV, language="lv")
        assert pipe.call_args.kwargs["generate_kwargs"] == {"language": "lv"}
        transcribe_bytes(pipe, _WAV)
        assert pipe.call_args.kwargs["generate_kwargs"] == {}, "never None: the ASR pipeline updates a dict (#23518)"


def _strict_pipe(inputs, *, return_timestamps, generate_kwargs):
    """Stand-in that handles ``generate_kwargs`` as transformers' ASR pipeline does: ``dict.update`` (#23518)."""
    forward_params: dict = {}
    forward_params.update(generate_kwargs)  # raises TypeError on None, as the real pipeline did
    return {"text": " ok ", "language": forward_params.get("language", "en")}


class TestNoLanguageHintReachesThePipelineAsADict:
    """#23518: with no hint (an upload routed to ``auto``) every Whisper call raised ``TypeError``."""

    def test_bytes_without_a_hint(self):
        assert transcribe_bytes(_strict_pipe, _WAV, mime="audio/wav").text == "ok"

    def test_bytes_with_a_hint_still_carry_it(self):
        assert transcribe_bytes(_strict_pipe, _WAV, mime="audio/wav", language="lv").language == "lv"

    def test_array_without_generate_kwargs(self):
        assert transcribe_array(_strict_pipe, [0.0, 0.1], 16000).text == "ok"


class TestTranscribeArray:
    def test_passes_raw_array_rate_and_generate_kwargs_untouched(self):
        pipe = MagicMock(return_value={"text": " hi ", "language": "en"})
        samples = [0.0, 0.1]
        kwargs = {"max_length": 448, "num_beams": 5, "temperature": 0.8}
        result = transcribe_array(pipe, samples, 16000, generate_kwargs=kwargs)
        assert result.text == "hi"
        (inputs,), call_kwargs = pipe.call_args
        assert inputs == {"raw": samples, "sampling_rate": 16000}
        assert call_kwargs["generate_kwargs"] == kwargs

    def test_non_dict_output_is_empty(self):
        assert transcribe_array(MagicMock(return_value=None), [0.0], 16000).text == ""


class TestWhisperDevice:
    """AUTOBOT_WHISPER_DEVICE (#17778): cpu is byte-identical to the historical call."""

    def _torch(self, monkeypatch, cuda):
        import types

        import media.audio.pipeline as module

        fake = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: cuda), float16="FP16")
        # torch is resolved through the shared loader, which caches process-wide: patch that seam (#22946).
        monkeypatch.setattr(module, "lazy_torch", lambda *a, **k: fake)

    def test_default_is_auto_cuda_fp16_when_available(self, monkeypatch):
        monkeypatch.delenv("AUTOBOT_WHISPER_DEVICE", raising=False)
        self._torch(monkeypatch, cuda=True)
        assert whisper_device_kwargs() == {"device": "cuda", "torch_dtype": "FP16"}

    def test_default_without_cuda_adds_no_device_or_dtype_kwargs(self, monkeypatch):
        monkeypatch.delenv("AUTOBOT_WHISPER_DEVICE", raising=False)
        self._torch(monkeypatch, cuda=False)
        assert whisper_device_kwargs() == {}

    def test_cpu_forces_the_historical_call_even_with_cuda(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_WHISPER_DEVICE", "cpu")
        self._torch(monkeypatch, cuda=True)
        assert whisper_device_kwargs() == {}

    def test_without_cuda_the_hf_pipeline_is_told_to_use_the_processor(self, monkeypatch):
        import media.audio.pipeline as module

        monkeypatch.delenv("AUTOBOT_WHISPER_DEVICE", raising=False)
        self._torch(monkeypatch, cuda=False)
        hf = MagicMock(return_value=MagicMock())
        monkeypatch.setattr(module, "hf_pipeline", hf, raising=False)
        monkeypatch.setattr(module, "_TRANSFORMERS_AVAILABLE", True)
        monkeypatch.setattr(module, "_whisper_pipeline", None)
        monkeypatch.setattr(module, "_whisper_retry_at", 0.0)
        monkeypatch.setattr("autobot_shared.pinned_model_registry.load_verified", lambda repo, loader: (loader("REV"),))
        monkeypatch.setattr(module.model_load, "local_copy", lambda _model_id: "/cache/snapshot")
        assert module.get_whisper_pipeline() is hf.return_value
        hf.assert_called_once_with(
            "automatic-speech-recognition", model="/cache/snapshot", revision="REV", device="cpu"
        )

    def test_auto_with_cuda_is_cuda_fp16(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_WHISPER_DEVICE", "auto")
        self._torch(monkeypatch, cuda=True)
        assert whisper_device_kwargs() == {"device": "cuda", "torch_dtype": "FP16"}

    def test_auto_without_cuda_is_cpu(self, monkeypatch):
        monkeypatch.setenv("AUTOBOT_WHISPER_DEVICE", "auto")
        self._torch(monkeypatch, cuda=False)
        assert whisper_device_kwargs() == {}

    def test_garbage_is_cpu_with_a_warning(self, monkeypatch):
        import media.audio.pipeline as module

        monkeypatch.setenv("AUTOBOT_WHISPER_DEVICE", "tpu")
        with patch.object(module.logger, "warning") as warn:
            assert whisper_device_kwargs() == {}
        assert warn.called

    def test_reported_device_is_the_loaded_pipelines(self, monkeypatch):
        import media.audio.pipeline as module

        monkeypatch.setattr(module, "_whisper_pipeline", MagicMock(device="cuda:0"))
        assert whisper_device() == "cuda:0"


class TestWhisperLoadableAfterADependencyFailure:
    """#22946: a transformers import that already failed makes Whisper unavailable, not merely failing."""

    def _ready(self, monkeypatch):
        import media.audio.pipeline as module

        monkeypatch.setattr(module, "_TRANSFORMERS_AVAILABLE", True)
        monkeypatch.setattr(module, "_whisper_pipeline", None)
        monkeypatch.setattr(module, "_whisper_integrity_error", None)
        monkeypatch.setattr(module, "_whisper_retry_at", 0.0)
        monkeypatch.setattr("autobot_shared.pinned_model_registry.get_pinned_revision", lambda name: "REV")
        return module

    def test_a_recorded_transformers_failure_makes_it_not_loadable(self, monkeypatch):
        module = self._ready(monkeypatch)
        monkeypatch.setattr(
            module, "recorded_failure", lambda name: ImportError("x") if name == "transformers" else None
        )
        assert module.whisper_loadable() is False
        assert module.whisper_dependency_failed() is True

    def test_without_a_recorded_failure_it_is_loadable(self, monkeypatch):
        module = self._ready(monkeypatch)
        monkeypatch.setattr(module, "recorded_failure", lambda name: None)
        monkeypatch.setattr(module, "hf_pipeline", MagicMock(), raising=False)
        assert module.whisper_loadable() is True

    def test_a_loaded_pipeline_and_an_integrity_error_still_read_loadable(self, monkeypatch):
        module = self._ready(monkeypatch)
        monkeypatch.setattr(module, "recorded_failure", lambda name: ImportError("x"))
        monkeypatch.setattr(module, "_whisper_pipeline", object())
        assert module.whisper_loadable() is True
        monkeypatch.setattr(module, "_whisper_pipeline", None)
        monkeypatch.setattr(module, "_whisper_integrity_error", RuntimeError("tampered"))
        assert module.whisper_loadable() is True

    def test_a_real_lazy_attr_that_failed_marks_the_dependency_failed(self, monkeypatch):
        from llm_shared.torch_loader import LazyAttr

        module = self._ready(monkeypatch)
        monkeypatch.setattr(module, "recorded_failure", lambda name: None)
        proxy = LazyAttr("no_such_package_22946", "pipeline")
        monkeypatch.setattr(module, "hf_pipeline", proxy, raising=False)
        assert module.whisper_dependency_failed() is False
        with __import__("pytest").raises(ImportError):
            proxy._resolve()
        assert isinstance(proxy.failure, Exception)
        assert module.whisper_dependency_failed() is True
        assert module.whisper_loadable() is False


class TestWhisperProviderReportsADependencyFailureAsUnavailable:
    def test_a_missing_pipe_after_a_dependency_failure_raises_provider_unavailable(self, monkeypatch):
        import pytest

        from voice_processing.providers import ProviderUnavailable
        from voice_processing.providers import whisper_provider as wp

        monkeypatch.setattr(wp, "get_whisper_pipeline", lambda: None)
        monkeypatch.setattr(wp, "whisper_dependency_failed", lambda: True)
        with pytest.raises(ProviderUnavailable):
            wp.WhisperProvider()._transcribe_blocking("a.wav", "en")

    def test_a_missing_pipe_without_one_stays_a_plain_whisper_error(self, monkeypatch):
        import pytest

        from voice_processing.providers import ProviderUnavailable
        from voice_processing.providers import whisper_provider as wp

        monkeypatch.setattr(wp, "get_whisper_pipeline", lambda: None)
        monkeypatch.setattr(wp, "whisper_dependency_failed", lambda: False)
        with pytest.raises(wp.WhisperUnavailableError) as raised:
            wp.WhisperProvider()._transcribe_blocking("a.wav", "en")
        assert not isinstance(raised.value, ProviderUnavailable)


def test_a_wav_header_that_states_no_data_is_left_to_the_decoder(tmp_path):
    """A cut-off or streamed WAV claims 0 bytes of audio: the decoder reads what is really there (#23779)."""
    path = str(tmp_path / "streamed.wav")
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
    with open(path, "ab") as fh:
        fh.write(b"\x00\x01" * 100)  # audio the header does not count
    assert speech_input._own_wav(path) is None


def test_a_wav_stating_a_tiny_rate_is_left_to_the_decoder(tmp_path):
    path = str(tmp_path / "slow.wav")
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(1)  # resampled here, these bytes would become hours of samples
        out.writeframes(bytes(2000))
    assert speech_input._own_wav(path) is None


def test_a_wav_with_an_unusually_high_rate_is_left_to_the_decoder(tmp_path):
    path = str(tmp_path / "fast.wav")
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(1_000_000)
        out.writeframes(bytes(2000))
    assert speech_input._own_wav(path) is None


@pytest.mark.parametrize(("name", "reaches_the_decoder"), [("old.m4a", True), ("blob", False)])
def test_a_stored_file_of_unknown_content_keeps_its_name_as_the_fallback(
    tmp_path, monkeypatch, name, reaches_the_decoder
):
    path = tmp_path / name
    path.write_bytes(b"\x00" * 64)
    ffmpeg = MagicMock(side_effect=RuntimeError("decoder reached"))
    monkeypatch.setattr(speech_input, "get_ffmpeg_service", ffmpeg)
    with pytest.raises(RuntimeError if reaches_the_decoder else UndecodableAudioError):
        speech_input.pcm_for_model(str(path))
    assert ffmpeg.called is reaches_the_decoder


def _spoken_wav(path, seconds: int) -> str:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        out.writeframes(b"\x00\x40" * 16000 * seconds)
    return str(path)


def test_audio_longer_than_the_whole_file_limit_is_heard_piece_by_piece(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOBOT_AUDIO_DECODE_MAX_SECONDS", "4")
    monkeypatch.setenv("AUTOBOT_KB_AUDIO_CHUNK_SECONDS", "3")
    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")

    class Copying:
        async def extract_audio(self, source, target, **_kwargs):
            shutil.copyfile(source, target)

    monkeypatch.setattr(speech_input, "get_ffmpeg_service", Copying)
    handed = []

    def model(inputs, **_kwargs):
        handed.append(len(inputs["raw"]) / 16000)
        return {"text": "part", "chunks": [{"text": "part", "timestamp": (0.0, 1.0)}]}

    heard = pipeline.transcribe_path(model, _spoken_wav(tmp_path / "long.wav", 10), timestamps=True)

    assert len(handed) >= 3 and max(handed) <= 5.0
    assert heard.text == " ".join(["part"] * len(handed))
    starts = [chunk["timestamp"][0] for chunk in heard.chunks]
    assert starts == sorted(starts) and starts[-1] > 6.0, "times are on the recording's clock"
    with pytest.raises(DecodingLimitError):
        speech_input.pcm_for_model(str(tmp_path / "long.wav"))


def test_decoded_audio_of_unknown_length_is_not_taken_whole(tmp_path, monkeypatch):
    class Broken:
        async def extract_audio(self, _source, target, **_kwargs):
            with open(target, "wb") as out:
                out.write(b"no wav")

    monkeypatch.setenv("AUTOBOT_MEDIA_DISK_RESERVE_BYTES", "0")
    monkeypatch.setattr(speech_input, "get_ffmpeg_service", Broken)
    read = MagicMock()
    monkeypatch.setattr(speech_input, "read_wav", read)
    source = tmp_path / "talk.ogg"
    source.write_bytes(b"OggS" + b"\x00" * 32)
    with pytest.raises(UndecodableAudioError):
        speech_input.pcm_for_model(str(source))
    read.assert_not_called()


def test_an_unreadable_file_is_not_reported_as_unknown_content(tmp_path):
    with pytest.raises(OSError):
        container.identify_file(str(tmp_path / "gone.mp3"))
