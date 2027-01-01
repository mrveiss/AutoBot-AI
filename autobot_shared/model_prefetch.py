# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Fetch (or check) the pinned HuggingFace models install provisions (#19869, #19738).

    python -m autobot_shared.model_prefetch            fetch each model at its pinned revision, then verify it
    python -m autobot_shared.model_prefetch --check    verify only; downloads nothing
    python -m autobot_shared.model_prefetch --language lv
                                                       the model of one language instead (#20110)

Run as the service user, with the same ``HF_HOME`` the backend runs with, so the files land in the cache the
backend reads. Every model is attempted; the exit status is 1 if any failed, and each failure is one line naming
the model, its pinned revision, what went wrong and the room left in the cache. A model already in the cache
costs no network.

No speech model is fetched by install, update or a start of the service: a person downloads it on the SLM's
speech page, or runs this with ``--speech``. Where recognition on this host is chosen and the model is not here,
the run says so. ``--speech`` on a connected host, with ``HF_HOME`` set to an empty folder, gives the cache to copy
to a host without internet.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, Sequence

from autobot_shared.env_utils import env_str
from autobot_shared.pinned_model_registry import (
    ModelIntegrityError,
    cached_snapshot,
    get_pinned_revision,
    pinned_weight_files,
    verify_cached_model,
)
from autobot_shared.ssot_constants import PATH, RetryConfig
from autobot_shared.ssot_hf_models import (
    PREFETCHED_HF_MODELS,
    SPEECH_CHOICE_FILE,
    SPEECH_MODEL_FILES_LOCK,
    SPEECH_SAVED_FILE,
    SPEECH_TAKEN_OVER_FILE,
    SPEECH_TO_TEXT_MODEL,
    hub_repo_folder,
    language_speech_model,
)

DEFAULT_RETRIES = RetryConfig.DEFAULT_RETRIES
DEFAULT_RETRY_DELAY_S = 30.0
#: Files besides the pinned weights a ``from_pretrained`` call reads.
_SUPPORT_PATTERNS = ["*.json", "*.txt", "*.model"]


def _cache_dir() -> Path:
    from huggingface_hub import constants  # noqa: PLC0415 -- heavy at import time

    return Path(constants.HF_HUB_CACHE)


def free_space(path: Path) -> str:
    """The room left where ``path`` is (or would be created), for a failure message."""
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return f"{shutil.disk_usage(probe).free / 1024**3:.1f} GiB free in {path}"


def _choice_file() -> Path:
    return PATH.PROJECT_ROOT / "config" / SPEECH_CHOICE_FILE


def _taken_over_record() -> Path:
    from autobot_shared.ssot_config import config  # noqa: PLC0415 -- only this question needs it

    return config.path.data_path / SPEECH_TAKEN_OVER_FILE


def _local_recognition_chosen() -> bool:
    """True when recognition on this host is saved, or is the default the environment names (#24187).

    Reads the choice as the backend does: a damaged file, or one gone missing after it existed, chooses nothing.
    """
    try:
        saved = json.loads(_choice_file().read_text(encoding="utf-8"))["asr_provider"]
    except FileNotFoundError:
        if _taken_over_record().exists() or _choice_file().with_name(SPEECH_SAVED_FILE).exists():
            return False
        saved = None
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if saved is not None and not (isinstance(saved, str) and saved.strip()):
        return False
    return (saved or env_str("TRANSCRIBER_ASR_PROVIDER", "").strip().lower()) in ("none", "local")


def _missing_speech_model_note() -> list[str]:
    """One line where recognition here is chosen but its model is not, since no run fetches it unasked."""
    if not _local_recognition_chosen() or cached_snapshot(SPEECH_TO_TEXT_MODEL) is not None:
        return []
    return [f"SKIPPED {SPEECH_TO_TEXT_MODEL}: not downloaded unasked; download it on the SLM speech page"]


def _snapshot(repo_id: str, revision: str, *, local_only: bool) -> None:
    from huggingface_hub import snapshot_download  # noqa: PLC0415 -- heavy at import time

    patterns = [*pinned_weight_files(repo_id), *_SUPPORT_PATTERNS]
    snapshot_download(repo_id, revision=revision, allow_patterns=patterns, local_files_only=local_only)


@contextlib.contextmanager
def _files_lock(repo_id: str) -> Iterator[bool]:
    """The lock the application's download writes under; False when another holds it (#24022)."""
    folder = _cache_dir() / hub_repo_folder(repo_id)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(folder / SPEECH_MODEL_FILES_LOCK, os.O_RDWR | os.O_CREAT, 0o660)
    except OSError:
        descriptor = None  # a cache this process cannot write is not one it can fetch into either
    if descriptor is None:
        yield True
        return
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            mine = True
        except BlockingIOError:
            mine = False
        except OSError:  # a file system without locks: fetch as if there were none
            mine = True
        yield mine
    finally:
        os.close(descriptor)


def _fetch_and_verify(repo_id: str, revision: str, retries: int, delay: float, sleep: Callable[[float], None]) -> None:
    attempts = retries + 1
    for attempt in range(1, attempts + 1):
        try:
            _snapshot(repo_id, revision, local_only=False)
            verify_cached_model(repo_id)
            return
        except ModelIntegrityError:
            raise  # a download that does not match its pin is not helped by trying again
        except Exception as exc:  # the hub raises many kinds: offline, 5xx, disk full, auth
            if attempt == attempts:
                raise RuntimeError(f"{type(exc).__name__}: {exc}") from exc
            sleep(delay)


def _check(repo_id: str, revision: str) -> None:
    _snapshot(repo_id, revision, local_only=True)
    verify_cached_model(repo_id)


def run(
    models: Sequence[str], *, check_only: bool, retries: int, delay: float, sleep: Callable[[float], None] = time.sleep
) -> list[str]:
    """One line per model: ``OK`` or ``FAILED``; never stops at the first failure."""
    lines = []
    for repo_id in models:
        revision = get_pinned_revision(repo_id)
        try:
            if check_only:
                _check(repo_id, revision)
            else:
                with _files_lock(repo_id) as mine:
                    if not mine:
                        lines.append(f"SKIPPED {repo_id} @ {revision}: a download in the application holds it")
                        continue
                    _fetch_and_verify(repo_id, revision, retries, delay, sleep)
            lines.append(f"OK {repo_id} @ {revision}")
        except Exception as exc:
            what = "is not in the cache" if check_only else f"could not be fetched after {retries + 1} attempts"
            lines.append(f"FAILED {repo_id} @ {revision} {what}: {exc}. {free_space(_cache_dir())}")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="verify the cache only; download nothing")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES)
    parser.add_argument("--delay", type=float, default=DEFAULT_RETRY_DELAY_S)
    parser.add_argument("--language", help="fetch the speech model of this language instead of the default set")
    parser.add_argument("--speech", action="store_true", help="also fetch the speech model")
    args = parser.parse_args(argv)
    models = PREFETCHED_HF_MODELS
    notes: list[str] = []
    if not args.speech:
        notes = [] if args.language else _missing_speech_model_note()
        models = tuple(model for model in models if model != SPEECH_TO_TEXT_MODEL)
    if args.language:
        if (own := language_speech_model(args.language)) is None:
            parser.error(f"language {args.language!r} has no speech model of its own")
        models = (own.model_id,)
    lines = run(models, check_only=args.check, retries=args.retries, delay=args.delay)
    print("\n".join(lines + notes))  # noqa: print -- the report install reads on stdout
    return 1 if any(line.startswith("FAILED") for line in lines) else 0


if __name__ == "__main__":
    sys.exit(main())
