# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A voice a running synthesis holds cannot be deleted under it; the lease ends with the render (#23315).

The worker's own code runs, loaded out of ``tts-worker.py.j2`` by ``testkit.tts_worker_template`` (#21363). Only
external things are faked: pocket_tts's model, ``torch``, ``soundfile`` and the FastAPI ``app`` decorator.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from fastapi import HTTPException

from testkit.tts_worker_template import load_tts_worker_template

_VOICE = "custom-1"
_STATE = "state-of-custom-1"


class _Tensor:
    def __init__(self, samples):
        self.samples = samples
        self.shape = samples.shape

    def numpy(self):
        return self.samples


class _Model:
    """Stands in for pocket_tts's ``TTSModel``: a render blocks until the test releases it."""

    sample_rate = 8000

    def __init__(self):
        self.started, self.release = threading.Event(), threading.Event()
        self.used, self.fail = [], False

    def generate_audio(self, state, text):
        self.used.append(state)
        self.started.set()
        assert self.release.wait(5)
        if self.fail:
            raise RuntimeError("render failed")
        return _Tensor(np.zeros(800, dtype=np.float32))

    def get_state_for_audio_prompt(self, path):
        """Loading a voice off disk; blocks like a render so a delete can be attempted during it."""
        self.started.set()
        assert self.release.wait(5)
        return f"loaded:{Path(path).stem}"

    def generate_audio_stream(self, state, text):
        self.used.append(state)
        while True:  # one 250 ms chunk per frame at 8 kHz, until cancelled or closed
            yield _Tensor(np.zeros(2000, dtype=np.float32))


class _App:
    """The FastAPI app's route decorators leave the handler as it is."""

    def __getattr__(self, _name):
        return lambda *_a, **_k: (lambda handler: handler)


def _soundfile():
    return types.SimpleNamespace(write=lambda buf, *_a, **_k: buf.write(b"RIFF"))


@pytest.fixture
def worker(tmp_path):
    (tmp_path / "metadata.json").write_text(json.dumps({"voices": {_VOICE: {"name": "Mine"}}}), encoding="utf-8")
    (tmp_path / f"{_VOICE}.safetensors").write_bytes(b"x")
    model = _Model()
    torch = types.SimpleNamespace(cat=lambda xs, dim=0: _Tensor(np.concatenate([x.samples for x in xs])))
    ns = load_tts_worker_template(
        {
            "_run_synthesis",
            "_run_synthesis_stream",
            "_stream_synthesis_async",
            "_resolve_leased",
            "delete_voice",
            "_voice_leases",
            "_voice_cache",
            "VOICE_IN_USE_CODE",
        },
        provide={
            "_model": model,
            "torch": torch,
            "app": _App(),
            "VOICES_DIR": tmp_path,
            "_voice_cache": {_VOICE: _STATE},  # computed by the model in use
        },
    )
    with patch.dict("sys.modules", {"soundfile": _soundfile()}):
        yield types.SimpleNamespace(ns=ns, model=model, dir=tmp_path)


def _delete(w):
    return asyncio.run(w.ns["delete_voice"](_VOICE))


def test_a_delete_during_a_render_is_refused_and_the_render_completes_in_its_voice(worker):
    out = []
    render = threading.Thread(target=lambda: out.append(worker.ns["_run_synthesis"]("hello", _VOICE)))
    render.start()
    assert worker.model.started.wait(5)
    with pytest.raises(HTTPException) as refused:
        _delete(worker)
    assert refused.value.status_code == 409 and refused.value.detail["code"] == "voice.in_use"
    assert (worker.dir / f"{_VOICE}.safetensors").exists()
    worker.model.release.set()
    render.join(5)
    assert out and worker.model.used == [_STATE] and worker.ns["_voice_leases"] == {}
    assert json.loads(_delete(worker).body) == {"deleted": _VOICE}  # the voice is free again once the render ends


def test_a_failed_render_releases_its_lease(worker):
    worker.model.fail = True
    worker.model.release.set()
    with pytest.raises(RuntimeError, match="render failed"):
        worker.ns["_run_synthesis"]("hello", _VOICE)
    assert worker.ns["_voice_leases"] == {}


@pytest.mark.parametrize("end", ["cancel_flag", "close"])
def test_a_cancelled_stream_releases_its_lease(worker, end):
    """Barge-in: the cancel flag stops the stream, or its consumer closes it; either way the lease ends once."""
    flag = threading.Event()
    stream = worker.ns["_run_synthesis_stream"]("hello", _VOICE, cancel_flag=flag)
    assert next(stream) == b"RIFF"
    assert worker.ns["_voice_leases"] == {_VOICE: 1}
    if end == "cancel_flag":
        flag.set()
        assert list(stream) == []
    else:
        stream.close()
    assert worker.ns["_voice_leases"] == {}


@pytest.mark.asyncio
async def test_a_barged_in_stream_releases_its_lease_after_its_thread_ends(worker):
    """The path a real cancel travels: the route's async bridge closes, sets the flag and awaits the thread."""
    stream = worker.ns["_stream_synthesis_async"]("hello", _VOICE)
    assert await stream.__anext__() == b"RIFF"
    await stream.aclose()
    assert worker.ns["_voice_leases"] == {}


def test_a_delete_while_the_stream_route_loads_the_voice_is_refused_and_caches_nothing_stale(worker):
    """The route's up-front resolve is leased, so a delete cannot pop the cache between its load and its write."""
    worker.ns["_voice_cache"].clear()
    loaded = []
    resolve = threading.Thread(target=lambda: loaded.append(worker.ns["_resolve_leased"](_VOICE)))
    resolve.start()
    assert worker.model.started.wait(5)
    with pytest.raises(HTTPException) as refused:
        _delete(worker)
    assert refused.value.status_code == 409
    worker.model.release.set()
    resolve.join(5)
    assert loaded == [f"loaded:{_VOICE}"] and worker.ns["_voice_leases"] == {}
    _delete(worker)
    assert _VOICE not in worker.ns["_voice_cache"]


def test_deleting_an_unheld_voice_behaves_as_before(worker):
    assert json.loads(_delete(worker).body) == {"deleted": _VOICE}
    assert not (worker.dir / f"{_VOICE}.safetensors").exists()
    assert json.loads((worker.dir / "metadata.json").read_text(encoding="utf-8")) == {"voices": {}}


@pytest.mark.parametrize(("voice_id", "status"), [("nobody", 404), (None, 400)])
def test_an_unknown_or_builtin_voice_delete_keeps_its_status(worker, voice_id, status):
    """The 404 is raised from the delete's worker thread and still reaches the route as before; None = a builtin."""
    target = voice_id or worker.ns["BUILTIN_VOICES"][0]
    with pytest.raises(HTTPException) as caught:
        asyncio.run(worker.ns["delete_voice"](target))
    assert caught.value.status_code == status
    assert (worker.dir / f"{_VOICE}.safetensors").exists()


def test_a_metadata_save_replaces_the_file_whole(worker):
    """A concurrent ``GET /voices`` reads the old or the new metadata, never a truncated file (#23315)."""
    _delete(worker)
    assert sorted(p.name for p in worker.dir.iterdir()) == ["metadata.json"]  # the staged temp file is gone


def _client_answering(status: int, body=None):
    from services.tts_client import TTSClient

    @asynccontextmanager
    async def tracked_request(*_a, **_k):
        yield types.SimpleNamespace(status=status, json=AsyncMock(return_value=body))

    return TTSClient(), MagicMock(tracked_request=tracked_request)


@pytest.mark.asyncio
async def test_the_client_raises_voice_in_use_on_a_409_and_keeps_its_bool_otherwise():
    from services.tts_client import TTSVoiceInUse

    client, http = _client_answering(409, {"detail": {"code": "voice.in_use", "message": "held"}})
    with patch("services.tts_client.get_http_client", return_value=http):
        with pytest.raises(TTSVoiceInUse):
            await client.delete_voice(_VOICE)
    for status, body, deleted in ((200, None, True), (404, None, False), (409, {"detail": "other"}, False)):
        client, http = _client_answering(status, body)
        with patch("services.tts_client.get_http_client", return_value=http):
            assert await client.delete_voice(_VOICE) is deleted


@pytest.mark.asyncio
async def test_the_api_answers_a_held_voice_with_a_coded_409_not_a_404():
    from api.voice_synthesis import voice_delete_api
    from services.tts_client import VOICE_IN_USE_CODE, TTSVoiceInUse

    tts = types.SimpleNamespace(delete_voice=AsyncMock(side_effect=TTSVoiceInUse(_VOICE)))
    with patch("services.speech_output.resolve_tts_provider", return_value=tts):
        with pytest.raises(HTTPException) as caught:
            await voice_delete_api(_VOICE)
    assert caught.value.status_code == 409 and caught.value.detail["code"] == VOICE_IN_USE_CODE


def test_the_worker_and_the_backend_use_the_same_code(worker):
    from services.tts_client import VOICE_IN_USE_CODE

    assert worker.ns["VOICE_IN_USE_CODE"] == VOICE_IN_USE_CODE


class _DeleteOnRelease:
    """The worker's lease lock, with one delete run the moment a holder first lets go of it."""

    def __init__(self):
        self.lock, self.delete = threading.Lock(), None

    def __enter__(self):
        self.lock.acquire()

    def __exit__(self, *_exc):
        self.lock.release()
        delete, self.delete = self.delete, None
        if delete:
            delete()


def test_a_voice_deleted_right_after_its_creation_does_not_return_to_the_cache(tmp_path):
    lock, model = _DeleteOnRelease(), MagicMock()
    ns = load_tts_worker_template(
        {"_run_create_voice", "delete_voice", "_voice_cache"},
        provide={
            "_model": model,
            "app": _App(),
            "VOICES_DIR": tmp_path,
            "_lease_lock": lock,
            "_read_reference": lambda _path: None,
        },
    )
    created = []
    export = lambda _state, path: Path(path).write_bytes(b"x")  # noqa: E731

    def delete():
        created.extend(json.loads((tmp_path / "metadata.json").read_text(encoding="utf-8"))["voices"])
        ns["_delete_voice_profile"](created[0])

    lock.delete = delete
    with patch.dict("sys.modules", {"pocket_tts": types.SimpleNamespace(export_model_state=export)}):
        vid = ns["_run_create_voice"]("mine", "ref.wav")

    assert created == [vid] and vid not in ns["_voice_cache"]
