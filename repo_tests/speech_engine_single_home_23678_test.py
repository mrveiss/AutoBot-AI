# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A speech engine is loaded only by its owner module (#23678).

A module that imports an engine package, names a transformers speech model class, or builds a transformers
speech or audio pipeline, is a second engine unless it is listed here. Sources are parsed with ``ast``, not imported.

What it cannot see: an engine loaded through a name computed at run time, an engine package this list does
not name, a speech model loaded through ``AutoModel``/``AutoProcessor`` by id, and code outside ``autobot-backend`` and ``autobot_shared`` (the TTS and NPU workers are engines).

Also: the audio connector imports no third-party package the backend install does not declare (#19863).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache

_ROOT = repo_root()
_SCANNED = ("autobot-backend", "autobot_shared")
_ENGINE_PACKAGES = frozenset(
    {"whisper", "faster_whisper", "whisperx", "pyttsx3", "vosk", "TTS", "gtts", "edge_tts", "speech_recognition"}
    | {"pocket_tts"}
)
_SPEECH_TASKS = frozenset(
    {"automatic-speech-recognition", "text-to-speech", "text-to-audio", "audio-classification"}
    | {"zero-shot-audio-classification"}
)
_SPEECH_CLASS = re.compile(
    r"(?:Whisper|Wav2Vec2|Hubert|WavLM|Speech2Text|SpeechT5|SeamlessM4T|Vits|Bark|Musicgen)\w*"
    r"(?:Model|Processor|FeatureExtractor|Tokenizer|ForConditionalGeneration|ForCTC|ForSpeechSeq2Seq"
    r"|ForSpeechToText|ForTextToSpeech|ForSpeechToSpeech|ForSequenceClassification)"
    r"|AutoModelFor(?:SpeechSeq2Seq|CTC|TextToWaveform|TextToSpectrogram|AudioClassification)"
    r"|\w+ForAudioClassification"
)

#: module -> the engine it owns
_OWNERS = {
    "autobot-backend/media/audio/pipeline.py": "the pinned Whisper pipeline",
    "autobot-backend/media/audio/microphone.py": "speech_recognition, for capture only",
    "autobot-backend/services/offline_speech.py": "pyttsx3",
    "autobot-backend/services/reserve_speech.py": "Coqui and gTTS",
    "autobot-backend/voice_processing/speech_recognition.py": "the Generic provider's Google and Sphinx",
    "autobot-backend/voice_processing/providers/vosk_provider.py": "Vosk",
    # Found when the guard learnt model classes; both predate it and are not yet folded in (#23689).
    "autobot-backend/multimodal_processor/processors/voice.py": "Wav2Vec2: embeddings and a second transcript",
    "autobot-backend/ai_hardware_accelerator.py": "Wav2Vec2 audio embeddings",
}
#: Owners that arrive with another branch (#23665); not required to exist.
_PENDING_OWNERS = frozenset({"autobot-backend/media/audio/recorded_model.py"})


def _imported_roots(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.ImportFrom) and not node.level:
        return [(node.module or "").split(".")[0]]
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in ("import_module", "__import__") and node.args and isinstance(node.args[0], ast.Constant):
            return [str(node.args[0].value).split(".")[0]]
    return []


def _transformers_names(tree: ast.AST) -> set[str]:
    """``transformers`` and every name *tree* imports it as."""
    aliases = {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name.split(".")[0] == "transformers" and alias.asname
    }
    return aliases | {"transformers"}


def _root_name(node: ast.AST) -> str:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else ""


def _speech_class_names(node: ast.AST, modules: set[str]) -> list[str]:
    """Names *node* takes from transformers: imported, dotted, or passed beside the string ``"transformers"``."""
    if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "transformers":
        return [alias.name for alias in node.names]
    if isinstance(node, ast.Attribute) and _root_name(node) in modules:
        return [node.attr]
    if isinstance(node, ast.Call):
        args = [*node.args, *(keyword.value for keyword in node.keywords if keyword.arg in ("module", "attr"))]
        strings = [arg.value for arg in args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]
        if "transformers" in strings:
            return strings
    return []


def _is_pipeline_value(value: ast.AST | None, modules: set[str]) -> bool:
    """``<transformers>.pipeline`` or ``LazyAttr("transformers", "pipeline")``."""
    if isinstance(value, ast.Attribute):
        return value.attr == "pipeline" and _root_name(value) in modules
    if isinstance(value, ast.Call) and getattr(value.func, "id", "") == "LazyAttr":
        given = dict(zip(("module", "attr"), value.args))
        given.update({keyword.arg: keyword.value for keyword in value.keywords})
        return [getattr(given.get(name), "value", None) for name in ("module", "attr")] == ["transformers", "pipeline"]
    return False


def _pipeline_aliases(tree: ast.AST, modules: set[str]) -> set[str]:
    """Every name *tree* gives transformers' ``pipeline``, by import or by assignment."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "transformers":
            aliases.update(alias.asname for alias in node.names if alias.name == "pipeline" and alias.asname)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and _is_pipeline_value(node.value, modules):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            aliases.update(getattr(target, "attr", getattr(target, "id", "")) for target in targets)
    return aliases - {""}


def _builds_speech_pipeline(node: ast.AST, aliases: set[str]) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    callee = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if "pipeline" not in callee and callee not in aliases:
        return False
    args = [*node.args, *(keyword.value for keyword in node.keywords)]
    return any(isinstance(arg, ast.Constant) and arg.value in _SPEECH_TASKS for arg in args)


def _loads_engine(tree: ast.AST) -> bool:
    modules = _transformers_names(tree)
    aliases = _pipeline_aliases(tree, modules)
    for node in ast.walk(tree):
        if _ENGINE_PACKAGES.intersection(_imported_roots(node)) or _builds_speech_pipeline(node, aliases):
            return True
        if any(_SPEECH_CLASS.fullmatch(name) for name in _speech_class_names(node, modules)):
            return True
    return False


def _sources() -> list[Path]:
    return [
        path
        for root in _SCANNED
        for path in sorted((_ROOT / root).rglob("*.py"))
        if not is_test_filename(path.name) and "tests" not in path.relative_to(_ROOT).parts
    ]


def _engine_modules() -> set[str]:
    found = set()
    for path in _sources():
        if _loads_engine(parse_cache.parse(path.read_text(encoding="utf-8"), str(path))):
            found.add(path.relative_to(_ROOT).as_posix())
    return found


def test_only_the_owners_load_a_speech_engine() -> None:
    extra = sorted(_engine_modules() - set(_OWNERS) - _PENDING_OWNERS)
    assert not extra, (
        f"{extra} load a speech engine. Use media/audio/pipeline.py or the speech provider registry to "
        "transcribe, and services/tts_client.py (or services/offline_speech.py) to speak (#23678)."
    )


def test_every_owner_still_loads_its_engine() -> None:
    """Keeps the list honest, and proves the scan reaches and recognises each owner."""
    assert sorted(set(_OWNERS) - _engine_modules()) == []


@pytest.mark.parametrize(
    "source",
    [
        "import whisper",
        "def f():\n    from vosk import Model",
        "from TTS.api import TTS",
        "importlib.import_module('pyttsx3')",
        "pipeline('automatic-speech-recognition', model=m)",
        "pipeline(task='automatic-speech-recognition')",
        "from transformers import WhisperForConditionalGeneration",
        "from transformers import AutoModelForSpeechSeq2Seq\nAutoModelForSpeechSeq2Seq.from_pretrained('m')",
        "from transformers import AutoModelForCTC",
        "from transformers.models.wav2vec2 import Wav2Vec2ForCTC",
        "import transformers\ntransformers.SpeechT5ForTextToSpeech.from_pretrained('m')",
        "Model = LazyAttr('transformers', 'VitsModel')",
        "from transformers import WhisperProcessor",
        "pipeline('text-to-speech', model=m)",
        "pipeline(task='text-to-audio')",
        "pipeline('audio-classification')",
        "pipeline(task='zero-shot-audio-classification')",
        "from transformers import Speech2TextForConditionalGeneration",
        "from transformers import Speech2Text2Processor",
        "from transformers import ASTForAudioClassification",
        "import transformers as tf\ntf.WhisperForConditionalGeneration.from_pretrained('m')",
        "import transformers as hf\nhf.models.whisper.WhisperModel",
        "import transformers.models.whisper as w\nw.WhisperModel",
        "hf_pipeline('automatic-speech-recognition', model=m)",
        "transformers.pipeline('text-to-speech')",
        "from transformers import pipeline as p\np('text-to-speech', model=m)",
        "asr = LazyAttr('transformers', 'pipeline')\nasr('automatic-speech-recognition', model=m)",
        "import transformers as tf\nbuild = tf.pipeline\nbuild('text-to-speech', model=m)",
        "asr = LazyAttr(module='transformers', attr='pipeline')\nasr(task='automatic-speech-recognition', model=m)",
        "asr = LazyAttr('transformers', attr='pipeline')\nasr('automatic-speech-recognition', model=m)",
        "Model = LazyAttr(module='transformers', attr='VitsModel')",
    ],
)
def test_the_detector_sees_each_way_of_loading_an_engine(source: str) -> None:
    assert _loads_engine(parse_cache.parse(source))


@pytest.mark.parametrize(
    "source",
    [
        "x = 'whisper'",
        "from .whisper import y",
        "from whisper_utils import z",
        "from transformers import AutoModelForCausalLM, CLIPModel",
        "x = 'WhisperForConditionalGeneration'",
        "x = 'text-to-speech'",
        "log('text to speech')",
        "pipeline('text-classification')",
        "register('text-to-speech')",
        "import transformers as tf\ntf.CLIPModel",
        "import torch as tf\ntf.WhisperForConditionalGeneration",
        "from transformers import AutoModelForSequenceClassification, BertForSequenceClassification",
        "Model = LazyAttr(module='transformers', attr='CLIPModel')",
        "build = LazyAttr(module='diffusers', attr='pipeline')\nbuild(task='automatic-speech-recognition')",
    ],
)
def test_contrast_a_mention_is_not_a_load(source: str) -> None:
    assert not _loads_engine(parse_cache.parse(source))


_ROOT = repo_root()
_CONNECTOR = _ROOT / "autobot-backend" / "knowledge" / "connectors" / "audio_connector.py"
_REQUIREMENTS = _ROOT / "autobot-backend" / "requirements.txt"
_FIRST_PARTY = frozenset({"autobot_shared", "knowledge", "media", "voice_processing"})
_DISTRIBUTIONS = {"yt_dlp": "yt-dlp"}


def _third_party_imports(source: str) -> set[str]:
    roots = set()
    for node in ast.walk(parse_cache.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            roots.add((node.module or "").split(".")[0])
    return roots - _FIRST_PARTY - set(sys.stdlib_module_names)


def _declared() -> set[str]:
    lines = _REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    return {m.group(0).lower() for line in lines if (m := re.match(r"[A-Za-z0-9][A-Za-z0-9_.-]*", line.strip()))}


def test_every_third_party_import_of_the_connector_is_declared() -> None:
    imports = _third_party_imports(_CONNECTOR.read_text(encoding="utf-8"))
    assert imports, "the scan found no third-party import at all"
    assert sorted(name for name in imports if _DISTRIBUTIONS.get(name, name).lower() not in _declared()) == []


def test_contrast_an_undeclared_import_is_reported() -> None:
    assert _third_party_imports("def f():\n    import whisper") - _declared() == {"whisper"}
