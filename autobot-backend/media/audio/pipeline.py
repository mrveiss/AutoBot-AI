# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Whisper transcription: the one pinned loader and inference path
# Issue #932: Implement actual audio transcription
# Issue #17778: the unused AudioPipeline wrapper was removed

"""The one pinned Whisper pipeline and its byte-level inference path."""

import asyncio
import contextlib
import io
import os
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable, Iterator

import numpy as np

from autobot_shared.audio_params import STT_SAMPLE_RATE
from autobot_shared.env_registry import env
from autobot_shared.env_utils import env_float
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_hf_models import SPEECH_TO_TEXT_MODEL, is_language_speech_model
from llm_shared.torch_loader import LazyAttr, lazy_torch, modules_available, recorded_failure
from media.audio import cpu_fallback, engine_turns, model_idle, model_load, model_use
from media.audio.container import identify_bytes
from media.audio.decode import UNDECODABLE_MESSAGE, NotPcmWavError, UndecodableAudioError, decode_audio_bytes
from media.audio.input_length import wav_seconds as _wav_seconds  # noqa: F401  (re-exported)
from media.audio.mime_suffixes import WHISPER_MIME_SUFFIXES, suffix_for_mime  # noqa: F401  (re-exported)
from media.audio.model_gate import may_load  # re-exported: callers ask the pipeline (#24187)
from media.audio.speech_input import WhisperTranscription, pcm_for_model
from media.audio.wav_reader import open_wav

# Optional: transformers Whisper pipeline for transcription, resolved on first use. Importing transformers here
# pulled torch in at module import time (#22946).
hf_pipeline = LazyAttr("transformers", "pipeline")
_TRANSFORMERS_AVAILABLE = modules_available("transformers")


logger = get_logger(__name__)

# Lazy singleton for the Whisper pipeline (expensive to load).
# Issue #10916: _whisper_pipeline_lock prevents two threads from both finding
# _whisper_pipeline is None and each calling hf_pipeline() concurrently.
# #17778: a failed load no longer latches "unavailable" for the process lifetime --
# it is retried after WHISPER_LOAD_RETRY_SECONDS. A ModelIntegrityError is the
# exception: it is remembered and re-raised, because a tampered model must never
# degrade into "unavailable" (which callers answer by falling through to a cloud).
_whisper_pipeline: Any | None = None
_whisper_pipeline_lock = threading.Lock()
# #17778: serialises the actual pipeline INVOCATION. The one HF pipeline is shared by
# the provider, VoiceProcessor and /voice/transcribe threads, and generation mutates
# the model's generation_config, so concurrent calls would race on it.
_whisper_inference_lock = threading.Lock()
# When the call now holding the lock runs out of its budget (monotonic seconds); None while nobody holds it.
_holder_deadline: float | None = None
_POLL_SECONDS = 1.0


class TranscriptionEngineHung(RuntimeError):
    """A speech inference has run past its budget and still holds the engine (#23121)."""

    def __init__(self) -> None:
        super().__init__("The local speech engine is not responding; a restart may be needed.")


class SpeechModelStalledError(TranscriptionEngineHung):
    """The model load made no progress for the configured time (#23783)."""

    def __init__(self) -> None:
        RuntimeError.__init__(
            self, "Loading the speech model stopped making progress. Check the network and run it again."
        )


def _inference_overdue() -> bool:
    deadline = _holder_deadline
    return deadline is not None and time.monotonic() >= deadline


def whisper_engine_hung() -> bool:
    """True while a call holds the engine past its budget, or a model load is stalled. True until it returns."""
    return model_load.load_left_behind() or _inference_overdue()


def inference_budget_seconds(audio_seconds: float | None) -> float:
    """How long one inference over *audio_seconds* of audio may take; None means the length is not known."""
    if audio_seconds is None:
        budget = env("AUTOBOT_WHISPER_BUDGET_UNKNOWN_SECONDS")
    else:
        per_second = env("AUTOBOT_WHISPER_BUDGET_PER_AUDIO_SECOND")
        budget = env("AUTOBOT_WHISPER_BUDGET_BASE_SECONDS") + per_second * audio_seconds
    return min(budget, env("AUTOBOT_WHISPER_BUDGET_MAX_SECONDS"))


@contextlib.contextmanager
def _inference(audio_seconds: float | None = None) -> Iterator[None]:
    """Hold the engine for one call. Waits as long as the holder is within its budget, however long the audio."""
    global _holder_deadline  # noqa: PLW0603
    # a stalled load of some model does not hold the engine; who goes first: engine_turns (#24558)
    if not engine_turns.take(_whisper_inference_lock, _POLL_SECONDS, _inference_overdue):
        raise TranscriptionEngineHung()
    try:
        _holder_deadline = time.monotonic() + inference_budget_seconds(audio_seconds)
        yield
    finally:
        _holder_deadline = None
        engine_turns.give_back(_whisper_inference_lock)


async def _ended(work: asyncio.Future, needed: set) -> None:
    """Return when *work* is done; raise when the engine or a model in *needed* is hung, whichever call holds it."""
    while True:
        done, _ = await asyncio.wait([work], timeout=_POLL_SECONDS)
        if done:
            return
        await model_load.check_load_progress()
        if model_load.stalled(needed):
            raise SpeechModelStalledError()
        if _inference_overdue():
            logger.error("A speech inference ran past its budget; the engine is unusable until it returns")
            raise TranscriptionEngineHung()


def _in_thread(func: Callable[..., Any], *args: Any) -> tuple[asyncio.Future, set]:
    """*func* in a worker thread, with the set of models it comes to wait for.

    The task's late failure is not reported as never retrieved.
    """
    with model_load.watching(set()) as needed:  # the task copies this context
        work = asyncio.ensure_future(model_load.in_speech_thread(func, *args))
    work.add_done_callback(lambda task: task.cancelled() or task.exception())
    return work, needed


async def run_inference(func: Callable[..., Any], *args: Any) -> Any:
    """*func* in a speech thread, for work that runs the engine: gives up when the engine is hung.

    The thread cannot be stopped; it is left behind and :class:`TranscriptionEngineHung` is raised.
    """
    work, needed = _in_thread(func, *args)
    await _ended(work, needed)
    return work.result()


_whisper_retry_at = 0.0
_whisper_integrity_error: Exception | None = None
WHISPER_MODEL = SPEECH_TO_TEXT_MODEL  # the one definition: autobot_shared/ssot_hf_models.py (#19869)
WHISPER_LOAD_RETRY_SECONDS = env_float("AUTOBOT_WHISPER_LOAD_RETRY_SECONDS", 60.0)


def whisper_device_kwargs() -> dict:
    """Extra ``pipeline()`` kwargs for ``AUTOBOT_WHISPER_DEVICE`` (#17778).

    ``auto`` (default): CUDA with float16 when ``torch.cuda.is_available()``,
    else ``{}``. ``cpu`` (and any unrecognised value, with a warning): ``{}`` --
    the historical CPU fp32 call, byte-identical.
    """
    from autobot_shared.env_registry import env

    choice = str(env("AUTOBOT_WHISPER_DEVICE")).strip().lower()
    if choice not in ("cpu", "auto"):
        logger.warning("AUTOBOT_WHISPER_DEVICE=%r is not cpu|auto; using cpu", choice)
        return {}
    if choice == "cpu":
        return {}
    torch = lazy_torch()  # a failed torch import is recorded once, not retried after the load-retry deadline

    if not torch.cuda.is_available():
        return {}
    return {"device": "cuda", "torch_dtype": torch.float16}


def whisper_device() -> str:
    """Where Whisper actually runs: the loaded pipeline's device, else what a load would use."""
    if (pipe := _whisper_pipeline) is not None:  # read once: it may be released meanwhile (#20097)
        return str(getattr(pipe, "device", "cpu"))
    return cpu_fallback.load_kwargs(whisper_device_kwargs)["device"]


def whisper_dependency_failed() -> bool:
    """True when importing transformers (or its pipeline export) already failed once in this process (#22946)."""
    return (
        recorded_failure("transformers") is not None
        or recorded_failure("torch") is not None
        or isinstance(getattr(hf_pipeline, "failure", None), Exception)
    )


def whisper_loadable() -> bool:
    """Cheap, NON-loading probe: is the pinned Whisper loaded, or worth trying to load?

    Safe on the event loop: it never touches the model. False when transformers is
    missing or already known not to import, the model is unpinned, or a recent load failure is still inside its
    retry window. True after an integrity failure, deliberately -- the caller must
    reach :func:`get_whisper_pipeline` and see the error rather than treat a
    tampered model as merely absent.
    """
    if _whisper_pipeline is not None or _whisper_integrity_error is not None:
        return True
    if not _TRANSFORMERS_AVAILABLE or whisper_dependency_failed():
        return False  # missing, or its import already failed once in this process (#22946)
    if time.monotonic() < _whisper_retry_at:
        return False
    from autobot_shared.pinned_model_registry import get_pinned_revision

    try:
        get_pinned_revision(WHISPER_MODEL)
    except KeyError:
        return False
    return True


def loaded_whisper_pipeline() -> Any | None:
    """The live-speech pipeline when it is already loaded; never starts or waits for a load."""
    return _whisper_pipeline


def get_whisper_pipeline() -> Any | None:
    """Lazy-load the Whisper pipeline; None if unavailable (thread-safe). BLOCKING on first use.

    Public since #17780. Call it from a worker thread (``asyncio.to_thread``), never on the event loop --
    the first call downloads/loads the model. Use :func:`whisper_loadable` for a cheap availability check.

    Raises:
        ModelIntegrityError: the cached model does not match its pin. Remembered, so
            every later call raises too.
    """
    if not _TRANSFORMERS_AVAILABLE or not may_load():
        return None
    if (pipe := model_idle.taken(WHISPER_MODEL, loaded_whisper_pipeline)) is not None:
        return pipe
    global _whisper_integrity_error  # noqa: PLW0603
    model_load.needs(WHISPER_MODEL)
    with model_load.only_loader(_whisper_pipeline_lock, WHISPER_MODEL):
        if _whisper_integrity_error is not None:  # replaced files are tried again
            from media.audio import recorded_model  # it imports this module

            _whisper_integrity_error = recorded_model.still_failing(WHISPER_MODEL, _whisper_integrity_error)
        if _whisper_integrity_error is not None:
            raise _whisper_integrity_error
        if _whisper_pipeline is None and time.monotonic() >= _whisper_retry_at:
            with model_load.loading(WHISPER_MODEL):
                _attempt_load()
    return _whisper_pipeline


def build_speech_pipeline(model_id: str, revision: str, off_card: bool = False) -> Any:
    """The one place a speech recognition pipeline is built; call it inside ``load_verified``. BLOCKING.

    *off_card*: on the processor, whatever the card's state: for one that could not be moved off it (#20095).
    """

    def build(on_cpu: bool) -> Any:
        kwargs, model = cpu_fallback.load_kwargs(whisper_device_kwargs, on_cpu), model_id  # #20095
        from voice_processing.providers import selection  # here: it loads the cloud providers

        language = is_language_speech_model(model_id)
        if language or model_id == WHISPER_MODEL or selection.recognition_choice() != selection.LOCAL:
            model = model_load.local_copy(model_id)  # then the hub is asked nothing (#24187)
        if language and kwargs["device"] == "cpu":
            kwargs = {**kwargs, "torch_dtype": "float32"}  # stored as float16, which a CPU computes badly
        return hf_pipeline("automatic-speech-recognition", model=model, revision=revision, **kwargs)

    rebuild = partial(cpu_fallback.load_again, model_id, partial(build_speech_pipeline, off_card=True))
    return cpu_fallback.build_with_fallback(build, rebuild, off_card)


def _swap_pipeline(pipe: Any, fresh: Any) -> None:
    global _whisper_pipeline  # noqa: PLW0603
    if _whisper_pipeline is not pipe:
        return
    _whisper_pipeline = fresh
    model_use.forget_pipeline(pipe)
    if fresh is None:
        model_use.no_longer_loaded(WHISPER_MODEL)
    else:
        model_use.register_pipeline(fresh, WHISPER_MODEL)


cpu_fallback.on_unusable(_swap_pipeline)


def _on_engine(pipe: Any, seconds: float | None, call: Callable[[Any], Any]) -> Any:
    """*call* under the engine lock, retried on the processor when the graphics card fails (#20095)."""

    def renew(moving: bool) -> None:
        global _holder_deadline  # noqa: PLW0603
        # how long moving a model takes does not follow from the length of the audio
        _holder_deadline = time.monotonic() + inference_budget_seconds(None if moving else seconds)

    with model_idle.in_use(pipe), _inference(seconds):
        return cpu_fallback.retry_on_cpu(pipe, call, renew)


def _attempt_load() -> None:
    """One load attempt; the caller holds ``_whisper_pipeline_lock``. Records failure state."""
    global _whisper_pipeline, _whisper_retry_at, _whisper_integrity_error  # noqa: PLW0603
    try:
        # #17780: verified by `load_verified`. #17124: assign only after, or a swallowed integrity error keeps it.
        from autobot_shared.pinned_model_registry import ModelIntegrityError, load_verified
        from media.audio import recorded_model  # it imports this module

        with model_idle.timed(WHISPER_MODEL), model_use.holding(WHISPER_MODEL, from_files=True):  # not removed (#24022)
            (_whisper_pipeline,) = load_verified(
                WHISPER_MODEL, lambda revision: build_speech_pipeline(WHISPER_MODEL, revision)
            )
            model_use.register_pipeline(_whisper_pipeline, WHISPER_MODEL)
            model_use.stays_loaded(WHISPER_MODEL)
        logger.info("Whisper pipeline loaded: %s on %s", WHISPER_MODEL, whisper_device())
    except model_use.BeingRemoved:
        logger.info("Whisper model not loaded: it is being removed")  # half removed files are no failed load
    except ModelIntegrityError as exc:
        logger.error("SECURITY: Whisper model failed its integrity check; refusing to serve: %s", exc)
        _whisper_integrity_error = exc
        recorded_model.mark_damaged(WHISPER_MODEL)
        raise
    except Exception as exc:
        recorded_model.check_after_failed_load(WHISPER_MODEL)
        logger.warning("Failed to load Whisper pipeline (retry in %.0fs): %s", WHISPER_LOAD_RETRY_SECONDS, exc)
        _whisper_pipeline = None
        _whisper_retry_at = time.monotonic() + WHISPER_LOAD_RETRY_SECONDS


#: Whisper's feature extractor pads/truncates to 30 s; more than 3000 mel frames
#: switches transformers to long-form generation, which REQUIRES timestamp tokens
#: (`_set_return_timestamps` in generation_whisper.py raises ValueError otherwise).
SHORT_FORM_SECONDS = 30.0


def _hear(pipe: Any, part: Any, timestamps: bool | str, generate_kwargs: dict, before: Callable | None) -> Any:
    """One call of the model over *part*, with the engine held."""

    def call(model_pipe: Any) -> Any:
        if before:
            before()
        given = dict(part) if isinstance(part, dict) else part  # the pipeline empties the dict it is handed
        return model_pipe(given, return_timestamps=timestamps, generate_kwargs=generate_kwargs)

    seconds = len(part["raw"]) / part["sampling_rate"] if isinstance(part, dict) else None  # for its budget
    return _as_transcription(_on_engine(pipe, seconds, call))


def _call_pipe(
    pipe: Any, inputs: Any, *, timestamps: bool | str, generate_kwargs: dict | None, before: Callable | None = None
) -> WhisperTranscription:
    """*inputs* through the model; *timestamps* selects ``return_timestamps`` (True for long-form).

    ``generate_kwargs`` is always a dict: the ASR pipeline runs ``forward_params.update(generate_kwargs)``, so an
    explicit ``None`` (no language hint, nothing to tune) raised ``TypeError`` on every auto-detect call (#23518).
    *before* runs with the engine held, ahead of each call; what it raises stops it. Samples longer than one
    piece are heard piece by piece, with the engine free in between (#24558).
    """
    from media.audio.chunked_transcription import by_the_piece  # it imports this module

    # neither removed (#24022) nor released (#20097) under a transcription, between its pieces too
    with model_use.transcribing(pipe), model_idle.in_use(pipe):
        return by_the_piece(inputs, lambda part: _hear(pipe, part, timestamps, generate_kwargs or {}, before))


def transcribe_path(
    pipe: Any,
    path: str,
    *,
    language: str = "",
    timestamps: bool = False,
    words: bool = False,
    before: Callable[[], None] | None = None,
) -> WhisperTranscription:
    """Run Whisper over the audio file at *path*. BLOCKING -- call via ``asyncio.to_thread``.

    The file-taking half of :func:`transcribe_bytes`. The model is handed the file's samples, never the file
    (:func:`~media.audio.speech_input.pcm_for_model`). *language* is a BCP-47 hint; empty means auto-detect.
    ``timestamps=True`` returns ``chunks`` with real ``timestamp`` pairs; audio over 30 s is always transcribed
    long-form, which needs them. *words*: one chunk per word (#23662). *before*: see :func:`_call_pipe`.
    """
    from media.audio.chunked_transcription import in_pieces  # it imports this module

    generate_kwargs = {"language": language} if language else None

    def hear(samples: Any) -> WhisperTranscription:
        wanted: bool | str = "word" if words else timestamps or len(samples) / STT_SAMPLE_RATE > SHORT_FORM_SECONDS
        inputs = {"raw": samples, "sampling_rate": STT_SAMPLE_RATE}
        return _call_pipe(pipe, inputs, timestamps=wanted, generate_kwargs=generate_kwargs, before=before)

    with model_idle.in_use(pipe):  # kept while the file is decoded and between its pieces (#20097)
        heard = pcm_for_model(path, long=lambda wav_path: in_pieces(wav_path, hear))
        return heard if isinstance(heard, WhisperTranscription) else hear(heard)


def transcribe_array(
    pipe: Any, samples: Any, sampling_rate: int, *, generate_kwargs: dict | None = None
) -> WhisperTranscription:
    """Run Whisper over decoded *samples* (mono float array). BLOCKING (#17778).

    The ndarray input the multimodal voice processor needs. The HF pipeline accepts
    ``{"raw": array, "sampling_rate": sr}`` and resamples to the model's rate itself.
    *generate_kwargs* reach ``model.generate`` untouched (e.g. the beam settings).
    Clips of at most 30 s keep ``return_timestamps=False``; longer ones use
    long-form (``return_timestamps=True``) and the text is the joined result.
    """
    long_form = len(samples) / float(sampling_rate) > SHORT_FORM_SECONDS
    inputs = {"raw": samples, "sampling_rate": sampling_rate}
    return _call_pipe(pipe, inputs, timestamps=long_form, generate_kwargs=generate_kwargs)


def _as_transcription(output: Any) -> WhisperTranscription:
    """Shape a pipeline output; anything but a dict is empty text."""
    if not isinstance(output, dict):
        return WhisperTranscription(text="", language="unknown", chunks=[])
    return WhisperTranscription(
        text=output.get("text", "").strip(),
        language=output.get("language", "unknown"),
        chunks=output.get("chunks", []),
    )


@dataclass(frozen=True)
class LanguageGuess:
    """Whisper's most likely spoken language for a clip, with its probability among the languages it knows."""

    code: str
    confidence: float


def identify_language_path(pipe: Any, path: str) -> LanguageGuess | None:
    """Whisper's own language identification over the first window of the WAV at *path*. BLOCKING (#22302).

    The decoder's first step after the start token predicts a language token. A softmax over those tokens
    alone gives each language's probability: the step ``generate`` takes when no language hint is given.
    None when the audio is not a readable PCM WAV, or the model has no language tokens (an English-only model).
    """
    lang_to_id = getattr(getattr(pipe.model, "generation_config", None), "lang_to_id", None)
    clip = _leading_clip(path, SHORT_FORM_SECONDS)
    if clip is None or not lang_to_id:
        return None
    return best_language(_first_step_logits(pipe, clip), lang_to_id)


def best_language(logits: Any, lang_to_id: dict) -> LanguageGuess:
    """The highest-probability language among *lang_to_id*'s ``<|xx|>`` tokens in a first-step *logits* row."""
    return ranked_languages(logits, lang_to_id)[0]


def ranked_languages(logits: Any, lang_to_id: dict) -> list[LanguageGuess]:
    """Every language in *lang_to_id* with its probability, most likely first."""
    tokens = list(lang_to_id)
    scores = np.array([float(logits[lang_to_id[token]]) for token in tokens], dtype=np.float64)
    probabilities = np.exp(scores - scores.max())
    probabilities /= probabilities.sum()
    order = np.argsort(-probabilities, kind="stable")
    return [LanguageGuess(code=tokens[i].strip("<|>"), confidence=float(probabilities[i])) for i in order]


def language_ranking_path(pipe: Any, path: str) -> list[LanguageGuess]:
    """Like :func:`identify_language_path`, but every candidate; empty when it cannot run. BLOCKING."""
    lang_to_id = getattr(getattr(pipe.model, "generation_config", None), "lang_to_id", None)
    clip = _leading_clip(path, SHORT_FORM_SECONDS)
    if clip is None or not lang_to_id:
        return []
    return ranked_languages(_first_step_logits(pipe, clip), lang_to_id)


def transcription_score(pipe: Any, path: str, language: str) -> float | None:
    """Mean log-probability per token of transcribing *path* as *language*; ``None`` if unmeasurable. BLOCKING.

    A measured value from the engine, used to choose between two candidate languages (#23663).
    """
    clip = _leading_clip(path, SHORT_FORM_SECONDS)
    if clip is None:
        return None
    torch = lazy_torch()

    def call(current: Any) -> Any:
        features = current.feature_extractor(clip, sampling_rate=STT_SAMPLE_RATE, return_tensors="pt").input_features
        features = features.to(device=current.model.device, dtype=current.model.dtype)
        with torch.no_grad():
            out = current.model.generate(
                features, language=language, task="transcribe", return_dict_in_generate=True, output_scores=True
            )
            return current.model.compute_transition_scores(out.sequences, out.scores, normalize_logits=True)

    try:
        scores = _on_engine(pipe, len(clip) / STT_SAMPLE_RATE, call)
        finite = scores[torch.isfinite(scores)]
        return float(finite.mean()) if finite.numel() else None
    except TranscriptionEngineHung:
        raise  # not a score that could not be taken: the process must be replaced
    except Exception as exc:
        logger.warning("Could not score a transcription: %s", type(exc).__name__)
        return None


def _first_step_logits(pipe: Any, clip: np.ndarray) -> np.ndarray:
    """One decoder step from the start token over *clip*'s features; the logits row it predicts."""
    torch = lazy_torch()

    def call(current: Any) -> Any:
        model = current.model
        features = current.feature_extractor(clip, sampling_rate=STT_SAMPLE_RATE, return_tensors="pt").input_features
        features = features.to(device=model.device, dtype=model.dtype)
        start = torch.tensor([[model.config.decoder_start_token_id]], device=model.device)
        with torch.no_grad():
            return model(input_features=features, decoder_input_ids=start, use_cache=False).logits

    return _on_engine(pipe, len(clip) / STT_SAMPLE_RATE, call)[0, -1].float().cpu().numpy()


def _leading_clip(path: str, seconds: float) -> np.ndarray | None:
    """The first *seconds* of the PCM WAV at *path*, as mono float32 at the model's rate; None if unreadable.

    Only the leading frames are read, so an hour-long recording is never decoded whole to pick its language.
    """
    try:
        with open_wav(path) as source:
            params = source.getparams()
            frames = source.readframes(int(params.framerate * seconds))
    except (wave.Error, EOFError, OSError):
        return None
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as leading:
        leading.setparams(params._replace(nframes=0))  # counted as written; the source's may not fit
        leading.writeframes(frames)
    try:
        return decode_audio_bytes(buffer.getvalue())
    except NotPcmWavError:
        return None


def transcribe_bytes(pipe: Any, audio_bytes: bytes, *, mime: str = "", language: str = "") -> WhisperTranscription:
    """Run Whisper over *audio_bytes*. BLOCKING -- call via ``asyncio.to_thread``.

    The one inference path (#17780): one model, one loader. Exceptions propagate, because the callers disagree
    about what a failure means, one returning empty text and another an error result.

    *language* is a BCP-47 hint; empty means auto-detect. A ``language`` entry is
    added to ``generate_kwargs`` only when set, preserving the voice route's
    behaviour without imposing it on the pipeline's (empty otherwise, #23518).
    Bytes that are no known container raise :class:`~media.audio.decode.UndecodableAudioError`.
    """
    suffix = identify_bytes(audio_bytes, f"speech{suffix_for_mime(mime)}")
    if suffix is None:
        raise UndecodableAudioError(UNDECODABLE_MESSAGE)
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = tmp.name
    try:
        return transcribe_path(pipe, tmp_path, language=language)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _transcribe_file_blocking(path: str, language: str) -> str | None:
    """Load (first use) and run the pinned pipeline over *path*; None if it cannot load."""
    from media.audio.recorded_model import recorded_pipeline  # it imports this module

    pipe, _choice = recorded_pipeline(get_whisper_pipeline, language, recording=True)  # a file, not live speech
    if pipe is None:
        return None
    return transcribe_path(pipe, path, language=language, timestamps=True).text


async def transcribe_file(path: str, *, language: str = "", timeout: float | None = None) -> str | None:
    """Transcribe a local audio file on this node with the one pinned pipeline (#20604).

    The single entry point for callers that hold a file path and want text
    (``NPUClient.transcribe_audio``). A chosen external provider gets the file (#24187); else it is
    recognised on this node, with no HTTP hop: no NPU transcription route exists. Returns None when the
    pipeline is unavailable, so the caller can fall back; raises ``asyncio.TimeoutError`` once *timeout*
    seconds have passed AND the inference thread has ended, so the caller's fallback never runs beside it
    (#23121). An inference past its own budget is not waited for: :class:`TranscriptionEngineHung` is
    raised. A first model load has no budget, so a caller that arrives during one waits for it past *timeout*.
    """
    from voice_processing import by_choice

    if (text := await by_choice.file_text(path, language)) is not None:
        return text
    work, needed = _in_thread(_transcribe_file_blocking, path, language)
    try:
        return await asyncio.wait_for(asyncio.shield(work), timeout)
    except asyncio.TimeoutError:
        logger.warning("Transcription exceeded %ss; waiting for its thread to end before giving up", timeout)
        await _ended(work, needed)
        if work.exception() is not None:
            logger.warning("The timed-out transcription then failed: %s", work.exception())
        raise
