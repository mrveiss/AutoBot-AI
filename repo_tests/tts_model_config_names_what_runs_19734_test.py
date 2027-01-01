# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#19734: no setting names a TTS model; the worker names the one the engine loaded."""

from __future__ import annotations

import ast
import os
import re
import types

import pytest
from repo_tests._paths import repo_root

from testkit.tts_worker_template import load_tts_worker_template
from tools.lint import _parse_cache as parse_cache

_ROLE = "autobot-slm-backend/ansible/roles/tts-worker"
#: The engine's own weights repository, which no setting chooses.
_ENGINE_MODEL = "kyutai/pocket-tts"


def _read(rel: str) -> str:
    return (repo_root() / _ROLE / rel).read_text(encoding="utf-8")


def test_no_setting_names_a_model() -> None:
    """The engine takes no model id, so a setting that named one would name a model that may not load."""
    role = repo_root() / _ROLE
    texts = [role / part / name for part in os.listdir(role) for name in os.listdir(role / part)]
    texts = [path for path in texts if path.is_file() and path.suffix != ".pyc"]  # bytecode is not the role's text
    assert role / "defaults/main.yml" in texts
    for path in texts:
        text = path.read_text(encoding="utf-8")
        assert "tts_model_id" not in text and "TTS_MODEL_ID" not in text, path.name


@pytest.mark.parametrize(
    "links", ["autobot-frontend/src/constants/keySourceLinks.ts", "autobot-slm-frontend/src/constants/modelLinks.ts"]
)
def test_the_licence_link_opens_the_model_that_runs(links: str) -> None:
    """The setup wizard asked people to accept the licence of a model the worker never loads (#23921)."""
    text = (repo_root() / links).read_text(encoding="utf-8")
    linked = re.findall(r"https://huggingface\.co/([\w./-]+)", text)
    assert [page for page in linked if page != "settings/tokens"] == [_ENGINE_MODEL]


@pytest.mark.parametrize(
    "cloning, expected", [(True, _ENGINE_MODEL), (False, f"{_ENGINE_MODEL}-without-voice-cloning")]
)
def test_the_loaded_model_is_named_from_the_engine_s_own_weights(cloning: bool, expected: str) -> None:
    config = types.SimpleNamespace(
        weights_path=f"hf://{_ENGINE_MODEL}/model.safetensors@abc",
        weights_path_without_voice_cloning=f"hf://{_ENGINE_MODEL}-without-voice-cloning/model.safetensors@abc",
    )
    model = types.SimpleNamespace(config=config, has_voice_cloning=cloning)

    assert load_tts_worker_template({"_loaded_model_name"})["_loaded_model_name"](model) == expected


def _as_python(template: str) -> str:
    """The template's Python with its Jinja tags rendered out: blocks dropped, expressions a placeholder."""
    text = re.sub(r"{#.*?#}", "", template, flags=re.S)
    text = re.sub(r"^[ \t]*{%-?.*?-?%}[ \t]*\n", "", text, flags=re.M | re.S)
    text = re.sub(r"{%-?.*?-?%}", "", text, flags=re.S)
    return re.sub(r"{{.*?}}", "None", text, flags=re.S)


def _calls_load_model(source: str) -> bool:
    """True only for an active ``TTSModel.load_model()`` call: comments and string literals don't count (#20759)."""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "load_model"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "TTSModel"
        for node in ast.walk(parse_cache.parse(_as_python(source)))
    )


def test_worker_and_predownload_load_the_same_way() -> None:
    for template in ("templates/tts-worker.py.j2", "templates/predownload-model.py.j2"):
        assert _calls_load_model(_read(template)), template


@pytest.mark.parametrize(
    "source, active",
    [
        ("model = TTSModel.load_model()\n", True),
        ("{% if x %}\nmodel = TTSModel.load_model()\n{% endif %}\n", True),
        ("# model = TTSModel.load_model()\nmodel = None\n", False),
        ('note = "TTSModel.load_model()"\n', False),
        ("model = OtherModel.load_model()\n", False),
    ],
    ids=["active", "inside-a-jinja-block", "comment-only", "string-only", "another-class"],
)
def test_the_loader_check_counts_only_an_active_call(source: str, active: bool) -> None:
    """Contrast pair: the check would pass a comment or a string if it matched text (#20759)."""
    assert _calls_load_model(source) is active


def test_the_startup_log_and_health_name_the_loaded_model() -> None:
    worker = _read("templates/tts-worker.py.j2")

    assert '"Pocket TTS model %s loaded' in worker
    assert '"model": _model_name,' in worker
