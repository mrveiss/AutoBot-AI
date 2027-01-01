# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The optional speech models a person can download, and where their files are (#24022).

:func:`optional_speech_models` is the one list. It reads the built-in registry; a speech engine
plugin's models join it here once that connection point exists (#23844).
"""

from __future__ import annotations

import fcntl
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from autobot_shared.pinned_model_registry import (
    PinnedFile,
    downloadable_files,
    get_pinned_revision,
    pinned_license,
)
from autobot_shared.ssot_hf_models import (
    LANGUAGE_SPEECH_MODELS,
    SPEECH_MODEL_FILES_LOCK,
    SPEECH_TO_TEXT_MODEL,
    hub_repo_folder,
)
from llm_shared.torch_loader import modules_available

_PARTIAL_DIR = ".autobot-partial"
#: The default speech model's language: it takes many (ISO 639 "mul"), so no one language's hint points at it.
_MANY_LANGUAGES = "mul"


@dataclass(frozen=True)
class SpeechModel:
    model_id: str
    language: str
    license: str
    files: tuple[PinnedFile, ...]

    @property
    def size_bytes(self) -> int:
        return sum(item.size for item in self.files)


def local_models_supported() -> bool:
    """Whether this install can run a local speech model at all.

    The one place that decides it: local models are to become an optional package (#23846), and this
    then asks whether that package is installed.
    """
    return modules_available("torch", "transformers")


def optional_speech_models() -> tuple[SpeechModel, ...]:
    """Every speech model a person can download; none where local models cannot run."""
    if not local_models_supported():
        return ()
    offered = [
        (SPEECH_TO_TEXT_MODEL, _MANY_LANGUAGES),
        *((m.model_id, code) for code, m in LANGUAGE_SPEECH_MODELS.items()),
    ]
    return tuple(
        SpeechModel(model_id, language, pinned_license(model_id), downloadable_files(model_id))
        for model_id, language in offered
        if downloadable_files(model_id)
    )


def find_speech_model(model_id: str) -> SpeechModel | None:
    return next((model for model in optional_speech_models() if model.model_id == model_id), None)


def model_cache_root() -> Path:
    """The model cache the backend loads from."""
    from huggingface_hub import constants  # noqa: PLC0415 -- heavy at import time

    return Path(constants.HF_HUB_CACHE)


def hub_endpoint() -> str:
    from huggingface_hub import constants  # noqa: PLC0415 -- heavy at import time

    return constants.ENDPOINT.rstrip("/")


def snapshot_dir(model_id: str) -> Path:
    return model_cache_root() / hub_repo_folder(model_id) / "snapshots" / get_pinned_revision(model_id)


def partial_dir(model_id: str) -> Path:
    """Where unfinished files wait: outside every snapshot, so no load can see them."""
    return model_cache_root() / _PARTIAL_DIR / hub_repo_folder(model_id) / get_pinned_revision(model_id)


def model_folder(model_id: str) -> Path:
    return model_cache_root() / hub_repo_folder(model_id)


def try_model_lock(model_id: str, name: str, *, shared: bool = False) -> int | None:
    """A ``flock`` on the lock file *name* in *model_id*'s folder: its descriptor, or None when another
    holds it. The kernel drops it when the descriptor is closed or the process dies. OSError when the
    file cannot be opened. An exclusive lock opens the file for writing, which network file systems ask for.
    """
    access = os.O_RDONLY if shared else os.O_RDWR
    descriptor = os.open(model_folder(model_id) / name, access | os.O_CREAT, 0o660)
    try:
        fcntl.flock(descriptor, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(descriptor)
        return None
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


#: Held by whoever changes a model's files: a download for as long as it writes, or a removal.
FILES_LOCK = SPEECH_MODEL_FILES_LOCK
#: Held shared by every load and transcription; a removal takes it exclusively.
USE_LOCK = ".autobot-use.lock"


def delete_model_files(model: SpeechModel) -> None:
    """Delete everything of *model* in the cache, and its partial download. BLOCKING.

    The caller holds both lock files, which stay: a lock file replaced under its holder would lock nothing.
    Every path comes from the pinned registry's own id for the model; KeyError for one it does not name.
    """
    get_pinned_revision(model.model_id)
    with os.scandir(model_folder(model.model_id)) as entries:
        for entry in entries:
            if entry.name in (FILES_LOCK, USE_LOCK):
                continue
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path)
            else:
                os.unlink(entry.path)
    partial = partial_dir(model.model_id).parent  # every revision's
    if partial.is_dir():
        shutil.rmtree(partial)


def _existing(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def free_bytes() -> int:
    return shutil.disk_usage(_existing(model_cache_root())).free


def cache_writable() -> bool:
    """Whether this process may write the model cache (a read-only mount answers no)."""
    return os.access(_existing(model_cache_root()), os.W_OK | os.X_OK)


def present_bytes(model: SpeechModel) -> int:
    """How much of *model* a download need not fetch again: whole files, and what it would continue. BLOCKING."""
    total = 0
    for item in model.files:
        final = snapshot_dir(model.model_id) / item.name
        part = partial_dir(model.model_id) / item.name
        whole = item.size if final.is_file() and final.stat().st_size == item.size else 0
        total += max(whole, min(part.stat().st_size, item.size) if part.is_file() else 0)
    return total
