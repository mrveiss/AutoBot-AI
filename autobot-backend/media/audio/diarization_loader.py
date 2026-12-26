# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Load the pinned speaker-separation pipeline with the secrets manager's token (#23661).

Every failure is a :class:`SeparationError` whose ``reason`` is stored on the recording and whose message
names the step to take. No message and no log line carries the token.
"""

from pathlib import Path
from typing import Any

from autobot_shared.logging_manager import get_logger
from autobot_shared.pinned_model_registry import (
    ModelIntegrityError,
    get_pinned_revision,
    pinned_weight_files,
    verify_cached_model,
)

logger = get_logger(__name__)

TOKEN_NAME = "HF_TOKEN"  # nosec B105  # the vault entry's name, not a secret

REASON_LIBRARY_MISSING = "library_missing"
REASON_TOKEN_MISSING = "token_missing"  # nosec B105  # a reason code
REASON_TOKEN_REJECTED = "token_rejected"  # nosec B105  # a reason code
REASON_TOKEN_UNREADABLE = "token_unreadable"  # nosec B105  # a reason code
REASON_LICENCE = "licence_not_accepted"
REASON_INTEGRITY = "model_integrity"
REASON_MEMORY = "not_enough_memory"
REASON_DISK = "disk_full"
REASON_ERROR = "error"

_MESSAGES = {
    REASON_TOKEN_MISSING: (
        "Speaker separation needs a Hugging Face token. Accept the licence of {repo} on huggingface.co, "
        "then store that account's token as HF_TOKEN on the Secrets page."
    ),
    REASON_TOKEN_REJECTED: "The HF_TOKEN was rejected by huggingface.co. Store a valid token on the Secrets page.",
    REASON_TOKEN_UNREADABLE: "HF_TOKEN is stored but cannot be read. Check the entry on the Secrets page.",
    REASON_LICENCE: (
        "The licence of {repo} is not accepted for this token. Sign in to huggingface.co as the token's "
        "account, open the {repo} model page and accept it."
    ),
    REASON_INTEGRITY: "The downloaded files of {repo} do not match their pinned digests; nothing was loaded.",
    REASON_ERROR: "The speaker-separation model {repo} could not be loaded; see the worker log.",
}


class SeparationError(RuntimeError):
    """Speaker separation cannot run, for the stored *reason*."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _refusal(reason: str, repo_id: str) -> SeparationError:
    return SeparationError(reason, _MESSAGES[reason].format(repo=repo_id))


def _resolve_token(repo_id: str) -> str:
    """The vault's current token, read on each load. The environment is never a source (#23661)."""
    from services.provider_key_vault import VaultKeyUnavailableError, resolve_provider_key

    try:
        token = resolve_provider_key(TOKEN_NAME, "")
    except VaultKeyUnavailableError:
        raise _refusal(REASON_TOKEN_UNREADABLE, repo_id) from None
    if not token:
        raise _refusal(REASON_TOKEN_MISSING, repo_id)
    return token


def _hub_reason(exc: Exception) -> str:
    """Name the refusal from the Hub's HTTP status: 401 is the token, 403 the licence."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return {401: REASON_TOKEN_REJECTED, 403: REASON_LICENCE}.get(status, REASON_ERROR)


def _fetch_files(repo_id: str, revision: str, token: str) -> None:
    """Download the pinned files ourselves: pyannote swallows the Hub's refusal and returns None."""
    from huggingface_hub import hf_hub_download

    for filename in ("config.yaml", *pinned_weight_files(repo_id)):
        hf_hub_download(repo_id, filename, revision=revision, token=token)


def _pipeline_from_hub(repo_id: str, revision: str, token: str) -> Any:
    from pyannote.audio import Pipeline
    from pyannote.audio.telemetry import set_telemetry_metrics

    set_telemetry_metrics(False)  # the library reports usage to its vendor by default; audio stays private
    return Pipeline.from_pretrained(repo_id, revision=revision, token=token)


def load_pipeline(repo_id: str) -> Any:
    """Fetch, verify, then load *repo_id* at its pinned revision. BLOCKING."""
    token = _resolve_token(repo_id)
    revision = get_pinned_revision(repo_id)
    try:
        if Path(repo_id).exists():  # a same-named directory would be loaded instead of the files checked below
            raise ModelIntegrityError(f"{repo_id!r} names an existing local path")
        _fetch_files(repo_id, revision, token)
        verify_cached_model(repo_id)  # before loading: a checkpoint is a pickle
        pipeline = _pipeline_from_hub(repo_id, revision, token)
    except ModelIntegrityError:
        logger.error("SECURITY: speaker-separation model failed its integrity check: %s", repo_id)
        raise _refusal(REASON_INTEGRITY, repo_id) from None
    except Exception as exc:
        logger.error("Loading %s failed: %s", repo_id, type(exc).__name__)
        raise _refusal(_hub_reason(exc), repo_id) from None
    if pipeline is None:
        raise _refusal(REASON_ERROR, repo_id)
    return pipeline
