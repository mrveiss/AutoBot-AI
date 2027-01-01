# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A path that can send audio outside AutoBot is listed here, with the choice that opens it (#20111).

Owner rulings of 2026-10-30/31: audio reaches a system outside AutoBot only when the user chose it, never as a
default or a fallback. Every tracked non-test python file, and the source of both frontends and the UI kit, is
read for the marks of such a path. A file with a mark must be in ``_PYTHON`` or ``_FRONTEND`` with exactly those
marks, its choice and the test that proves the choice. The lists are compared in both directions, so a scan that
read nothing fails instead of passing.

Marks: a call of a network recogniser of ``speech_recognition``; an import of a speech service SDK; a string naming
a speech service address or LLM audio input; an upload labelled as audio; a speech provider class that is external,
or that imports a network client without saying so; a realtime voice provider; the browser's speech recogniser; a
WebRTC peer connection.

What it cannot see: a second send of the same kind inside a listed file; a recogniser, SDK, address or upload this
module does not name, or one put together at run time; audio sent as an ordinary file by a general tool (a
messaging upload, an HTTP or terminal tool, MCP); audio written as text into an LLM prompt; templates and other
non-python server files; and whether the listed choice is really asked when the audio leaves, which the named
behaviour tests show.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import NamedTuple

import pytest
from repo_tests._docstring_restatement import docstring_node_ids
from repo_tests._paths import repo_root

from autobot_shared.testfile_names import is_test_filename
from tools.lint import _parse_cache as parse_cache
from tools.lint._comment_syntax import code_lines
from tools.lint._scan_helpers import tracked_paths


class Listed(NamedTuple):
    """One file with an audio exit: its marks, the choice that opens it, and the test of that choice."""

    marks: frozenset[str]
    choice: str
    proof: str
    test: str


_ROOT = repo_root()
_MIN_PYTHON_FILES = 3000
_MIN_FRONTEND_FILES = 1000

_CONSENT = "autobot-backend/voice_processing/providers/external_consent_18233_test.py"
_CHOSEN = "test_the_chosen_provider_and_no_other_gets_the_audio"
_NOT_CHOSEN = "test_stored_keys_and_no_selection_send_nothing"
_REALTIME = "autobot-backend/voice_processing/realtime/registry_test.py"
_REALTIME_TEST = "test_no_usable_choice_sends_nothing_anywhere"
_ASR = "the saved transcriber provider (administrator) or TRANSCRIBER_ASR_PROVIDER; none by default"
_RTC = "AUTOBOT_VOICE_REALTIME_PROVIDER or an administrator's override, then realtime mode; none by default"
_PROVIDERS = "autobot-backend/voice_processing/providers"


def _listed(marks: str, choice: str, proof: str, test: str) -> Listed:
    return Listed(frozenset(marks.split()), choice, proof, test)


_PYTHON = {
    f"{_PROVIDERS}/cloud/base.py": _listed("external-provider", _ASR, _CONSENT, _NOT_CHOSEN),
    f"{_PROVIDERS}/cloud/deepgram_provider.py": _listed("external-provider audio-upload", _ASR, _CONSENT, _CHOSEN),
    f"{_PROVIDERS}/cloud/assemblyai_provider.py": _listed("external-provider", _ASR, _CONSENT, _NOT_CHOSEN),
    f"{_PROVIDERS}/cloud/google_provider.py": _listed(
        "external-provider speech-sdk", _ASR, _CONSENT, "test_a_choice_withdrawn_during_google_waits_stops_the_send"
    ),
    f"{_PROVIDERS}/generic_provider.py": _listed("external-provider", _ASR, _CONSENT, _NOT_CHOSEN),
    f"{_PROVIDERS}/lv/tilde_provider.py": _listed(
        "external-provider speech-address audio-upload", _ASR, _CONSENT, _CHOSEN
    ),
    "autobot-backend/voice_processing/speech_recognition.py": _listed(
        "network-recogniser", _ASR, _CONSENT, "test_a_choice_withdrawn_during_the_generic_egress_check_stops_the_send"
    ),
    "autobot-backend/voice_processing/realtime/openai_provider.py": _listed(
        "realtime-provider speech-address audio-upload", _RTC, _REALTIME, _REALTIME_TEST
    ),
    "autobot-backend/voice_processing/realtime/seam.py": _listed("realtime-provider", _RTC, _REALTIME, _REALTIME_TEST),
    "autobot-backend/constants/speech_constants.py": _listed(
        "speech-address", "the address the Generic provider's send is checked against", _CONSENT, _NOT_CHOSEN
    ),
    "autobot_shared/env_registry_voice.py": _listed(
        "speech-address", "default addresses of the cloud providers; sends nothing", _CONSENT, _NOT_CHOSEN
    ),
    "autobot-backend/services/tts_client.py": _listed(
        "audio-upload",
        "a voice sample goes to AutoBot's own TTS worker",
        "autobot-backend/media/audio/reference_wav_test.py",
        "test_the_tts_client_clone_path_gives_the_same_typed_rejection_and_keeps_a_5xx_unavailable",
    ),
}

_ENGINE_TEST = "autobot-frontend/src/composables/__tests__/useVoiceConversation.engine.test.ts"
_FRONTEND = {
    "autobot-frontend/src/composables/browserSpeech.ts": _listed(
        "browser-recogniser",
        "the person's browser speech setting; off by default",
        _ENGINE_TEST,
        "is handed out only after the choice, and only when the browser has one",
    ),
    "autobot-slm-frontend/src/composables/slmBrowserRecognition.ts": _listed(
        "browser-recogniser",
        "the console's browser speech setting; off by default",
        "autobot-slm-frontend/src/views/tools/admin/VoiceTool.speechInput.test.ts",
        "records one utterance, sends it to AutoBot and never touches the browser recogniser",
    ),
    "autobot-frontend/src/composables/useRealtimeVoice.ts": _listed("peer-connection", _RTC, _REALTIME, _REALTIME_TEST),
}

#: module -> the only file that may import it, where the choice is asked before it is started
_ONLY_IMPORTER = {
    "slmBrowserRecognition": "autobot-slm-frontend/src/composables/useSlmSpeechInput.ts",
    "useRealtimeVoice": "autobot-frontend/src/composables/useVoiceConversation.ts",
}

_NETWORK_RECOGNISERS = frozenset(
    f"recognize_{name}"
    for name in ("google google_cloud wit azure bing lex houndify amazon assemblyai ibm api openai groq".split())
)
_SPEECH_SDKS = ("deepgram", "assemblyai", "elevenlabs", "google.cloud.speech", "azure.cognitiveservices.speech")
_NETWORK_CLIENTS = ("aiohttp", "httpx", "requests", "urllib.request", "websockets", "autobot_shared.http_client")
_ADDRESS = re.compile(
    r"api\.(?:deepgram|assemblyai|elevenlabs|tilde)\.(?:com|io)|api\.ultravox\.ai|speech\.googleapis\.com"
    r"|speech\.microsoft\.com|/speech-api/|/audio/(?:transcriptions|translations)|/realtime/calls|/v1/realtime|^input_audio$"
)
_EXTERNAL_BASES = frozenset(
    "CloudSpeechProvider DeepgramProvider AssemblyAIProvider GoogleSpeechProvider TildeProvider GenericProvider".split()
)
_REALTIME_BASES = frozenset({"RealtimeVoiceProvider", "_SeamProvider", "OpenAIRealtimeProvider"})


def _name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def _imports(node: ast.AST) -> list[str]:
    """The dotted modules *node* imports, ``from a import b`` giving both ``a`` and ``a.b``."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and not node.level:
        return [node.module or ""] + [f"{node.module}.{alias.name}" for alias in node.names]
    if isinstance(node, ast.Call) and _name(node.func) in ("import_module", "__import__") and node.args:
        return [str(getattr(node.args[0], "value", ""))]
    return []


def _from(modules: list[str], packages: tuple[str, ...]) -> bool:
    return any(module == package or module.startswith(f"{package}.") for module in modules for package in packages)


def _is_audio_label(value: ast.AST | None) -> bool:
    text = getattr(value, "value", None)
    return isinstance(text, str) and (text.startswith("audio/") or text == "application/sdp")


def _call_marks(node: ast.AST) -> set[str]:
    """A network recogniser, called or fetched by name, and an upload labelled as audio."""
    if isinstance(node, ast.Dict):
        labelled = any(
            getattr(key, "value", None) == "Content-Type" and _is_audio_label(value)
            for key, value in zip(node.keys, node.values)
        )
        return {"audio-upload"} if labelled else set()
    if not isinstance(node, ast.Call):
        return set()
    marks = set()
    fetched = getattr(node.args[1], "value", "") if _name(node.func) == "getattr" and len(node.args) > 1 else ""
    if {_name(node.func), fetched} & _NETWORK_RECOGNISERS:
        marks.add("network-recogniser")
    labels = [keyword.value for keyword in node.keywords if keyword.arg == "content_type"]
    if _name(node.func) == "add_field" and any(map(_is_audio_label, labels)):
        marks.add("audio-upload")
    return marks


def _says_external(node: ast.ClassDef) -> bool | None:
    """What the class body assigns to ``is_external``; None when it says nothing."""
    for item in node.body:
        if isinstance(item, (ast.Assign, ast.AnnAssign)):
            targets = item.targets if isinstance(item, ast.Assign) else [item.target]
            if "is_external" in [_name(target) for target in targets]:
                return getattr(item.value, "value", None) is True
    return None


def _class_marks(node: ast.ClassDef, networked: bool) -> set[str]:
    bases = {_name(base) for base in node.bases}
    if bases & _REALTIME_BASES:
        return {"realtime-provider"}
    says = _says_external(node)
    if says or (says is None and bases & _EXTERNAL_BASES):
        return {"external-provider"}
    if networked and bases & (_EXTERNAL_BASES | {"SpeechProvider"}):
        return {"undeclared-network-provider"}
    return set()


def python_marks(tree: ast.AST) -> set[str]:
    """The marks of an audio exit in one parsed python file."""
    nodes = list(ast.walk(tree))
    modules = [module for node in nodes for module in _imports(node)]
    networked = _from(modules, _NETWORK_CLIENTS)
    prose = docstring_node_ids(tree)
    marks = {"speech-sdk"} if _from(modules, _SPEECH_SDKS) else set()
    for node in nodes:
        marks |= _call_marks(node)
        if isinstance(node, ast.ClassDef):
            marks |= _class_marks(node, networked)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            if _ADDRESS.search(node.value):
                marks.add("speech-address")
        elif isinstance(node, ast.Attribute) and node.attr in ("transcriptions", "translations"):
            if _name(node.value) == "audio":
                marks.add("speech-address")
    return marks


_BROWSER = {
    "browser-recogniser": re.compile(r"\b(?:webkit|moz|ms)?SpeechRecognition\b"),
    "peer-connection": re.compile(r"\b(?:webkit)?RTCPeerConnection\b"),
    "speech-address": _ADDRESS,
}


def frontend_marks(source: str, name: str) -> set[str]:
    """The marks of an audio exit in the code (not the comments) of one frontend file."""
    code = "\n".join(line.text for line in code_lines(source, name=name, strip_trailing=True))
    return {mark for mark, pattern in _BROWSER.items() if pattern.search(code)}


def _is_test(path: str) -> bool:
    parts = path.split("/")
    return is_test_filename(parts[-1]) or bool({"tests", "__tests__", "fixtures"} & set(parts[:-1]))


def _python_files(root: Path) -> list[str]:
    return [
        path
        for path in tracked_paths(root, "*.py")
        if not (_is_test(path) or path.startswith(("repo_tests/", "docs/")))
    ]


def _frontend_files(root: Path) -> list[str]:
    trees = ("autobot-frontend/src", "autobot-slm-frontend/src", "libs/autobot-ui")
    return [
        path
        for path in tracked_paths(root, *trees)
        if path.endswith((".ts", ".vue", ".js"))
        and not path.endswith((".d.ts", ".stories.ts"))
        and "types/generated" not in path
        and not _is_test(path)
    ]


def _read(path: str) -> str:
    return (_ROOT / path).read_text(encoding="utf-8")


def unlisted(found: dict[str, set[str]], listed: dict[str, Listed]) -> list[str]:
    """One line for each file whose marks differ from its entry, in either direction."""
    return [
        f"{path}: found {sorted(found.get(path, ()))}, listed {sorted(listed[path].marks if path in listed else ())}"
        for path in sorted(set(found) | set(listed))
        if found.get(path, set()) != (listed[path].marks if path in listed else set())
    ]


_HOW = (
    "Audio may leave AutoBot only by an explicit user choice, never by default or as a fallback (#20111). Put the "
    "path behind that choice, test it, and list the file here with the choice and the test:\n  "
)


def test_every_python_audio_exit_is_listed() -> None:
    files = _python_files(_ROOT)
    assert len(files) >= _MIN_PYTHON_FILES, f"only {len(files)} python files read: the scan lost its reach"
    found = {path: marks for path in files if (marks := python_marks(parse_cache.parse(_read(path), path)))}
    differences = unlisted(found, _PYTHON)
    assert not differences, _HOW + "\n  ".join(differences)


def test_every_frontend_audio_exit_is_listed() -> None:
    files = _frontend_files(_ROOT)
    assert len(files) >= _MIN_FRONTEND_FILES, f"only {len(files)} frontend files read: the scan lost its reach"
    found = {path: marks for path in files if (marks := frontend_marks(_read(path), path))}
    differences = unlisted(found, _FRONTEND)
    assert not differences, _HOW + "\n  ".join(differences)


@pytest.mark.parametrize("module", sorted(_ONLY_IMPORTER))
def test_a_gated_module_is_imported_only_where_the_choice_is_asked(module: str) -> None:
    imported = re.compile(rf"""(?:from\s+|import\(\s*)['"][^'"]*\b{module}['"]""")
    importers = [path for path in _frontend_files(_ROOT) if imported.search(_read(path))]
    assert importers == [_ONLY_IMPORTER[module]]


@pytest.mark.parametrize("path", sorted({**_PYTHON, **_FRONTEND}))
def test_each_listed_choice_names_a_test_that_exists(path: str) -> None:
    entry = {**_PYTHON, **_FRONTEND}[path]
    assert entry.choice and entry.test in _read(entry.proof), f"{entry.proof} has no test {entry.test!r}"


@pytest.mark.parametrize(
    ("source", "mark"),
    [
        ("recognizer.recognize_google(audio)", "network-recogniser"),
        ("getattr(recognizer, 'recognize_azure')(audio)", "network-recogniser"),
        ("from google.cloud import speech", "speech-sdk"),
        ("def f():\n    import deepgram", "speech-sdk"),
        ("url = 'https://api.deepgram.com/v1/listen'", "speech-address"),
        ("client.audio.transcriptions.create(file=f)", "speech-address"),
        ("part = {'type': 'input_audio'}", "speech-address"),
        ("form.add_field('file', data, content_type='audio/wav')", "audio-upload"),
        ("headers = {'Content-Type': 'audio/ogg'}", "audio-upload"),
        ("class P(SpeechProvider):\n    is_external = True", "external-provider"),
        ("class P(CloudSpeechProvider):\n    pass", "external-provider"),
        ("import aiohttp\nclass P(SpeechProvider):\n    pass", "undeclared-network-provider"),
        ("import httpx\nclass P(GenericProvider):\n    is_external = False", "undeclared-network-provider"),
        ("class P(RealtimeVoiceProvider):\n    pass", "realtime-provider"),
    ],
)
def test_control_a_new_python_exit_is_reported(source: str, mark: str) -> None:
    found = {"autobot-backend/new_module.py": python_marks(parse_cache.parse(source))}
    assert mark in found["autobot-backend/new_module.py"]
    assert unlisted(found, {}), "a file with an unlisted mark must be reported"


@pytest.mark.parametrize(
    ("source", "mark"),
    [
        ("const R = window.webkitSpeechRecognition", "browser-recogniser"),
        ("const r = new SpeechRecognition()", "browser-recogniser"),
        ("const peer = new RTCPeerConnection()", "peer-connection"),
        ("fetch('https://api.assemblyai.com/v2/upload', { body: blob })", "speech-address"),
    ],
)
def test_control_a_new_frontend_exit_is_reported(source: str, mark: str) -> None:
    assert frontend_marks(source, "new.ts") == {mark}


@pytest.mark.parametrize(
    "source",
    [
        "recognizer.recognize_sphinx(audio)",
        "import speech_recognition",
        "def f():\n    'Posts to https://api.deepgram.com/v1/listen.'",
        "class P(SpeechProvider):\n    is_external = False",
        "Response(content=wav, media_type='audio/wav')",
    ],
)
def test_contrast_a_local_engine_or_a_mention_is_not_an_exit(source: str) -> None:
    assert python_marks(parse_cache.parse(source)) == set()


def test_contrast_a_comment_is_not_an_exit() -> None:
    source = "// webkitSpeechRecognition\n/* new RTCPeerConnection() */\nconst list: SpeechRecognitionResultList = x"
    assert frontend_marks(source, "new.ts") == set()


def test_contrast_a_listed_exit_that_is_gone_is_reported() -> None:
    assert unlisted({}, _FRONTEND), "an entry with nothing behind it must be reported"
