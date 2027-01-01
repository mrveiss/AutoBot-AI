# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The voices in use are warm again after a restart (#21365): the deployed list module and the template's own code.

Only the model is faked; a "restart" is a second load of the worker over the same voices directory.
"""

import asyncio
import json
import threading
import time
from unittest.mock import MagicMock

import pytest
import yaml

from autobot_shared.env_registry import REGISTRY
from autobot_shared.paths import project_root
from testkit.tts_worker_template import load_tts_recent_voices, load_tts_worker_template

_ROLE = project_root() / "autobot-slm-backend" / "ansible" / "roles" / "tts-worker"
_LIST = "recent-voices.json"
_WAIT_S = 5.0


class _Model:
    sample_rate = 24000

    def __init__(self):
        self.computed = []

    def get_state_for_audio_prompt(self, prompt):
        self.computed.append(str(prompt).rsplit("/", 1)[-1].removesuffix(".safetensors"))
        return f"state:{self.computed[-1]}"

    def generate_audio(self, _state, _text):
        return "audio"

    def generate_audio_stream(self, _state, _text):
        return iter(())


def _worker(voices_dir, *names, **provide):
    wanted = {"_run_synthesis", "_warm_recent_voices", "_voice_cache", *names}
    base = {"_model": _Model(), "VOICES_DIR": voices_dir, "_rated_wav": lambda *_a: b"wav"}
    return load_tts_worker_template(wanted, provide={**base, **provide})


def _voices(tmp_path, *ids):
    for voice_id in ids:
        (tmp_path / f"{voice_id}.safetensors").write_bytes(b"x")


def _list(tmp_path, *pairs):
    body = {"voices": [{"id": vid, "used": used} for vid, used in pairs]}
    (tmp_path / _LIST).write_text(json.dumps(body), encoding="utf-8")


def _listed(tmp_path):
    return [entry["id"] for entry in json.loads((tmp_path / _LIST).read_text(encoding="utf-8"))["voices"]]


def test_the_voices_used_before_a_restart_are_warm_after_it_most_recent_first(tmp_path):
    _voices(tmp_path, "aaaa1111", "bbbb2222")
    before = _worker(tmp_path)
    for voice_id in ("aaaa1111", "bbbb2222", "marius", "alba"):
        before["_run_synthesis"]("a private sentence", voice_id)

    after = _worker(tmp_path)
    after["_warm_recent_voices"]()

    assert after["_model"].computed == ["marius", "bbbb2222", "aaaa1111"]
    assert set(after["_voice_cache"]) == {"marius", "bbbb2222", "aaaa1111"}
    stored = json.loads((tmp_path / _LIST).read_text(encoding="utf-8"))["voices"]
    assert all(set(entry) == {"id", "used"} for entry in stored)
    assert "private" not in (tmp_path / _LIST).read_text(encoding="utf-8")


def test_a_streamed_render_is_remembered_too(tmp_path):
    worker = _worker(tmp_path, "_run_synthesis_stream")

    list(worker["_run_synthesis_stream"]("hi", "marius"))

    assert _listed(tmp_path) == ["marius"]


def test_the_list_is_bounded_in_number_and_age(tmp_path):
    now = time.time()
    _list(tmp_path, ("jean", now - 10), ("azelma", now - 31 * 86400), ("javert", now - 20), ("fantine", now - 30))
    module = load_tts_recent_voices()

    assert module.recent_voices(tmp_path / _LIST, 2, 30) == ["jean", "javert"]
    module.remember_voice(tmp_path / _LIST, "cosette", 2, 30)

    assert _listed(tmp_path) == ["cosette", "jean"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [_LIST]  # the staged file is gone


def test_a_bound_of_zero_remembers_and_warms_nothing(tmp_path):
    worker = _worker(tmp_path, TTS_WARM_VOICES=0)

    worker["_run_synthesis"]("hi", "marius")

    assert not (tmp_path / _LIST).exists()


@pytest.mark.parametrize(
    "content",
    [None, b"", b"{not json", b"\xff\xfe", b"[1]", b'{"voices": 3}', b'{"voices": [1, {"id": 2, "used": "x"}]}'],
)
def test_a_missing_or_damaged_list_reads_as_empty_and_is_replaced(tmp_path, content):
    if content is not None:
        (tmp_path / _LIST).write_bytes(content)
    worker = _worker(tmp_path)

    worker["_warm_recent_voices"]()
    assert worker["_model"].computed == []
    worker["_run_synthesis"]("hi", "marius")

    assert _listed(tmp_path) == ["marius"]


def test_a_list_that_cannot_be_saved_does_not_fail_the_render(tmp_path):
    worker = _worker(tmp_path / "no-such-directory")

    assert worker["_run_synthesis"]("hi", "marius") == b"wav"


def test_a_deleted_or_failing_voice_is_skipped_and_the_rest_are_warmed(tmp_path):
    _voices(tmp_path, "dead0000")
    now = time.time()
    _list(tmp_path, ("gone9999", now), ("dead0000", now - 1), ("marius", now - 2))
    model = _Model()
    compute = model.get_state_for_audio_prompt

    def failing(prompt):
        if "dead0000" in str(prompt):
            raise RuntimeError("damaged profile")
        return compute(prompt)

    model.get_state_for_audio_prompt = failing
    worker = _worker(tmp_path, _model=model)

    worker["_warm_recent_voices"]()

    assert set(worker["_voice_cache"]) == {"marius"}
    assert _listed(tmp_path) == ["dead0000", "marius"]  # the deleted one is forgotten, the failing one kept


def test_a_deleted_voice_leaves_the_list(tmp_path):
    _voices(tmp_path, "aaaa1111")
    (tmp_path / "metadata.json").write_text(json.dumps({"voices": {"aaaa1111": {}}}), encoding="utf-8")
    _list(tmp_path, ("aaaa1111", time.time()))
    worker = _worker(tmp_path, "_delete_voice_profile")

    worker["_delete_voice_profile"]("aaaa1111")

    assert _listed(tmp_path) == []


def test_warm_up_waits_while_a_request_is_rendering(tmp_path):
    _list(tmp_path, ("marius", time.time()))
    worker = _worker(tmp_path, "_voice_lease")
    warm = threading.Thread(target=worker["_warm_recent_voices"], daemon=True)

    with worker["_voice_lease"]("alba"):
        warm.start()
        warm.join(0.2)
        assert warm.is_alive() and worker["_model"].computed == []
    warm.join(_WAIT_S)

    assert not warm.is_alive() and worker["_model"].computed == ["marius"]


def test_the_worker_serves_after_the_default_voice_while_the_others_are_still_warming():
    release, order = threading.Event(), []

    def warm_rest():
        release.wait(_WAIT_S)
        order.append("others")

    worker = load_tts_worker_template(
        {"lifespan"},
        provide={
            "_preload_watermark": lambda: None,
            "_load_model": lambda: (True, None),
            "_prewarm_default_voice": lambda: order.append("default"),
            "_warm_recent_voices": warm_rest,
        },
    )

    async def serve():
        async with worker["lifespan"](MagicMock()):
            order.append("serving")
            release.set()

    asyncio.run(serve())
    for thread in threading.enumerate():
        if thread.name == "warm-voices":
            thread.join(_WAIT_S)

    assert order == ["default", "serving", "others"]


def test_the_role_passes_the_settings_and_deploys_the_module():
    defaults = yaml.safe_load((_ROLE / "defaults" / "main.yml").read_text(encoding="utf-8"))
    env = (_ROLE / "templates" / "tts-worker.env.j2").read_text(encoding="utf-8")
    tasks = yaml.safe_load((_ROLE / "tasks" / "code_only.yml").read_text(encoding="utf-8"))

    for name in ("TTS_WARM_VOICES", "TTS_WARM_VOICES_MAX_AGE_DAYS"):
        assert f"{name}={{{{ {name.lower()} }}}}" in env
        assert REGISTRY[name].default == defaults[name.lower()]
    assert any(task.get("ansible.builtin.copy", {}).get("src") == "tts_recent_voices.py" for task in tasks)
