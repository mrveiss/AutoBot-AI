# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Revision-pinned, integrity-verified HuggingFace model registry (#13034).

Every ``from_pretrained`` call in this repo resolved a bare model name against
the upstream default branch, which is mutable -- the same call could return
different weights on different days, and 18 ``# nosec B615`` suppressions
asserted "revision pinning managed operationally" with no registry, lockfile,
or bump procedure actually implementing that.

Split out of ``ssot_config.py`` rather than added inline: that file is
ratchet-frozen at 3298 lines with no slack, and the ratchet forbids raising a
ceiling to make room -- the same reason ``env_registry_slm.py`` exists as its
own module instead of growing ``env_registry.py``.

How a pin was obtained (the bump procedure -- do this, don't guess a SHA):
see ``docs/developer/MODEL_REVISION_PINNING.md``'s "Bump procedure" section
for the exact commands. Kept in one place rather than duplicated here so the
two copies can't drift.

Every value in ``_REGISTRY`` below was obtained exactly this way against the
live HuggingFace API, not guessed or reconstructed -- a fabricated hash here
would be worse than no pin at all, since it would either never verify (fail
closed permanently) or, if it happened to be wrong in a way that still let
some load through, provide false assurance.

Owner: whoever adds or bumps an entry recorded their name/date in the entry's
comment below (#13034 AC5, "document who owns the bump procedure"). A pin
with no bump procedure rots and gets re-suppressed -- recording the mechanism
here is part of the fix, not a nice-to-have.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TypeVar

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)

T = TypeVar("T")


class ModelIntegrityError(RuntimeError):
    """A downloaded model's weights don't match its pinned digest, or nothing
    matched at all -- fail closed rather than load an unverified artifact."""


@dataclass(frozen=True)
class PinnedModel:
    """One registered model: an exact revision plus the weight file(s) whose
    content is verified against the pinned revision after download.

    ``weight_digests`` deliberately allows more than one filename: some repos
    ship both ``pytorch_model.bin`` and ``model.safetensors`` for the same
    weights, and which one ``from_pretrained`` actually fetches can depend on
    the installed ``transformers``/``safetensors`` versions. Verification
    checks whichever of these files the local cache actually has.

    ``no_weight_files`` is the one legitimate reason to register a model with
    an empty ``weight_digests`` (#17087): a repo that is a pipeline/config
    definition rather than a set of weights (no ``pytorch_model.bin`` /
    ``*.safetensors`` of its own) has nothing for ``verify_cached_model`` to
    hash. Set explicitly and reviewed, not inferred from an empty dict, so a
    model that should have digests but is missing them by omission still
    fails ``test_every_registered_model_declares_at_least_one_weight_digest``.
    """

    repo_id: str
    revision: str
    weight_digests: dict[str, str] = field(default_factory=dict)
    no_weight_files: bool = False
    #: Files a load reads besides the weights; set for a model loaded strictly from the cache (#20110).
    load_files: tuple[str, ...] = ()
    #: Set for a model a person can download from the interface (#24022): the size in bytes of every
    #: weight and load file, and the licence it is published under.
    file_sizes: dict[str, int] = field(default_factory=dict)
    license: str = ""
    #: sha256 of load files, checked when downloaded and at every load (#24022).
    load_file_digests: dict[str, str] = field(default_factory=dict)


# Bumped by: mrveiss, 2026-09-17, via the procedure in this module's docstring.
_REGISTRY: dict[str, PinnedModel] = {
    "openai/clip-vit-base-patch32": PinnedModel(
        repo_id="openai/clip-vit-base-patch32",
        revision="3d74acf9a28c67741b2f4f2ea7635f0aaf6f0268",
        weight_digests={
            "pytorch_model.bin": "a63082132ba4f97a80bea76823f544493bffa8082296d62d71581a4feff1576f",
        },
    ),
    "facebook/wav2vec2-base-960h": PinnedModel(
        repo_id="facebook/wav2vec2-base-960h",
        revision="22aad52d435eb6dbaf354bdad9b0da84ce7d6156",
        weight_digests={
            "model.safetensors": "8aa76ab2243c81747a1f832954586bc566090c83a0ac167df6f31f0fa917d74a",
        },
    ),
    "openai/whisper-base": PinnedModel(
        repo_id="openai/whisper-base",
        revision="e37978b90ca9030d5170a5c07aadb050351a65bb",
        weight_digests={
            "model.safetensors": "07cadb9f25677c8d50df603e66a98fbd842cce45047139baeb16e6219a1e807b",
        },
        load_files=(
            "added_tokens.json",
            "config.json",
            "generation_config.json",
            "merges.txt",
            "normalizer.json",
            "preprocessor_config.json",
            "special_tokens_map.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "vocab.json",
        ),
        load_file_digests={
            # pragma: allowlist nextline secret
            "added_tokens.json": "9715fd2243b6f06a5858b5e32950d2853f73dd5bc201aafcf76f5082a2d8acd1",
            # pragma: allowlist nextline secret
            "config.json": "a153c53883a6799b6f056b4a8d1a515c9926d03994682ba88a7616618d7da0c1",
            # pragma: allowlist nextline secret
            "generation_config.json": "444b3f636d2fff89dd9ecf549e2a085b61f7ff0fa0246d4628bac6a3b8cc9ba4",
            # pragma: allowlist nextline secret
            "merges.txt": "2df2990a395e35e8dfbc7511e08c12d56018d8d04691e0133e5d63b21e154dc6",
            # pragma: allowlist nextline secret
            "normalizer.json": "bf1c507dc8724ca9cf9903640dacfb69dae2f00edee4f21ceba106a7392f26dd",
            # pragma: allowlist nextline secret
            "preprocessor_config.json": "9b5cd03a36fbb8a627c64d98a5b5b126ead95a77720723944487311f0110b666",
            # pragma: allowlist nextline secret
            "special_tokens_map.json": "e67ae3a0aaa99abcd9f187138e12db1f65c16a14761c50ef10eef2c174a7a691",
            # pragma: allowlist nextline secret
            "tokenizer.json": "27fc476bfe7f17299480be2273fc0608e4d5a99aba2ab5dec5374b4482d1a566",
            # pragma: allowlist nextline secret
            "tokenizer_config.json": "2a4c4281cf9f51ac6ccc406fdc711a087afe6530f671fa7b80953edc498275ce",
            # pragma: allowlist nextline secret
            "vocab.json": "8f680bba319e01a653d2e8a5dbc17a9157179e0576e6ce74ce0c06356c6e24f9",
        },
        file_sizes={
            "added_tokens.json": 34604,
            "config.json": 1983,
            "generation_config.json": 3807,
            "merges.txt": 493869,
            "model.safetensors": 290403936,
            "normalizer.json": 52666,
            "preprocessor_config.json": 184990,
            "special_tokens_map.json": 2194,
            "tokenizer.json": 2480466,
            "tokenizer_config.json": 282683,
            "vocab.json": 835550,
        },
        license="Apache-2.0",
    ),
    # Bumped by: mrveiss, 2026-12-23, via the procedure in this module's docstring (#23664).
    "openai/whisper-small": PinnedModel(
        repo_id="openai/whisper-small",
        revision="973afd24965f72e36ca33b3055d56a652f456b4d",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "1d7734884874f1a1513ed9aa760a4f8e97aaa02fd6d93a3a85d27b2ae9ca596b",
        },
    ),
    # Bumped by: mrveiss, 2026-12-23, via the procedure in this module's docstring (#23664).
    "openai/whisper-large-v3-turbo": PinnedModel(
        repo_id="openai/whisper-large-v3-turbo",
        revision="41f01f3fe87f28c78e2fbf8b568835947dd65ed9",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "542566a422ae4f3fd23f1ba11add198fca01bbf82e66e6a2857b3f608b1eb9d1",
        },
    ),
    # Bumped by: mrveiss, 2026-12-27, via the procedure in this module's docstring (#20110).
    "AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19": PinnedModel(
        repo_id="AiLab-IMCS-UL/whisper-large-v3-lv-late-cv19",
        revision="94d86513ea085c962af2bd689dd7d1122496e16d",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "93a8b56a15d9e8688980f1eb11220733ee9b77b8b22cc4202667fe6dd3b3e16d",
        },
        load_files=(
            "added_tokens.json",
            "config.json",
            "generation_config.json",
            "merges.txt",
            "normalizer.json",
            "preprocessor_config.json",
            "special_tokens_map.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "vocab.json",
        ),
        load_file_digests={
            # pragma: allowlist nextline secret
            "added_tokens.json": "3c51f66c4c21f9e126970078f11ae77a78c74aee8df606ee9daba86e467108e0",
            # pragma: allowlist nextline secret
            "config.json": "020a83b547008eb2ecc975177ae8fd2ec433d11922758fcd027cbfdc2391b008",
            # pragma: allowlist nextline secret
            "generation_config.json": "1fa3a7174c4e41dfb0c5e53a8e8698827598c554415ed85467435aa579f5958e",
            # pragma: allowlist nextline secret
            "merges.txt": "2df2990a395e35e8dfbc7511e08c12d56018d8d04691e0133e5d63b21e154dc6",
            # pragma: allowlist nextline secret
            "normalizer.json": "bf1c507dc8724ca9cf9903640dacfb69dae2f00edee4f21ceba106a7392f26dd",
            # pragma: allowlist nextline secret
            "preprocessor_config.json": "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711",
            # pragma: allowlist nextline secret
            "special_tokens_map.json": "1e1978667caa0fc7f70ac7186b1dec353ddbe1f4e832e153a8ca7ccdb4ea647d",
            # pragma: allowlist nextline secret
            "tokenizer.json": "67fad8f06f1ca34aecd0a271812bb085d551d30fa5f69c01813de1166f5d1814",
            # pragma: allowlist nextline secret
            "tokenizer_config.json": "33334581bdf1ec5e35daa45de0c6ef2735e5f9ee68bb7fdb6a6a18087f3b2bea",
            # pragma: allowlist nextline secret
            "vocab.json": "6788c80b082e9b0d1393147d3a3e62ba19285ac0c82ace8e5ef00f37ead58971",
        },
        file_sizes={
            "added_tokens.json": 34648,
            "config.json": 1268,
            "generation_config.json": 3898,
            "merges.txt": 493869,
            "model.safetensors": 3219908024,
            "normalizer.json": 52666,
            "preprocessor_config.json": 340,
            "special_tokens_map.json": 1751,
            "tokenizer.json": 2481353,
            "tokenizer_config.json": 282864,
            "vocab.json": 835528,
        },
        license="Apache-2.0",
    ),
    "Salesforce/blip2-opt-2.7b": PinnedModel(
        repo_id="Salesforce/blip2-opt-2.7b",
        revision="59a1ef6c1e5117b3f65523d1c6066825bcf315e3",
        weight_digests={
            "model-00001-of-00002.safetensors": "b81228c9ac1b3dee1731ee71d51fe3b2c34f915019c44c25a793b51300ae24fc",
            "model-00002-of-00002.safetensors": "536bd73b8f1de7d94f503b23fea2eaa4f7f3ea5f74f8f874fcb21d6df1555a19",
        },
    ),
    "microsoft/codebert-base": PinnedModel(
        repo_id="microsoft/codebert-base",
        revision="3b0952feddeffad0063f274080e3c23d75e7eb39",
        weight_digests={
            "pytorch_model.bin": "28b61fd8fa069f6bc966f4cb9572a4026ab2a784fca8fb224020d91b744e32d6",
        },
    ),
    # Bumped by: mrveiss, 2026-09-19, via the procedure in this module's docstring (#17087).
    # no_weight_files: this repo ships a pyannote Pipeline *definition*
    # (config.yaml + benchmark data), not weights -- nothing for
    # verify_cached_model() to hash. config.yaml itself is gated (requires an
    # authenticated, license-accepted HF session to read), so the sub-model
    # repos it points to for the actual segmentation/embedding weights cannot
    # be resolved and pinned from here -- a stated gap, not a silent one; see
    # diarization_service.py's own comment.
    "pyannote/speaker-diarization-3.1": PinnedModel(
        repo_id="pyannote/speaker-diarization-3.1",
        revision="84fd25912480287da0247647c3d2b4853cb3ee5d",  # pragma: allowlist secret
        no_weight_files=True,
    ),
    # Bumped by: mrveiss, 2026-12-23 (#23661). The speaker-separation pipeline transcription loads. One
    # repo holds the pipeline config and all of its sub-models (segmentation, embedding, PLDA), referenced
    # as "$model/<subfolder>", which pyannote.audio 4.x resolves at the parent's revision, so this one pin
    # covers them. The 3.1 definition above cannot be fully pinned on 4.x: its constructor also loads a
    # PLDA from this repo with no revision. The repo is gated, so the raw LFS pointers answer 401; the
    # revision and digests are the Hub API's own (``/api/models/<repo>?blobs=true``), copied verbatim.
    # ``config.yaml`` has the revision pin only: it is not an LFS file, so the API gives no sha256 (#23776).
    "pyannote/speaker-diarization-community-1": PinnedModel(
        repo_id="pyannote/speaker-diarization-community-1",
        revision="3533c8cf8e369892e6b79ff1bf80f7b0286a54ee",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "embedding/pytorch_model.bin": "6f10ff60898a1d185fa22e1d11e0bfa8a92efec811f11bca48cb8cafebefd929",
            # pragma: allowlist nextline secret
            "plda/plda.npz": "9b77bcd840692710dd3496f62ecfeed8d8e5f002fd991b785079b244eab7d255",
            # pragma: allowlist nextline secret
            "plda/xvec_transform.npz": "325f1ce8e48f7e55e9c8aa47e05d2766b7c48c4b25b8de8dd751e7a4cc5fbe8f",
            # pragma: allowlist nextline secret
            "segmentation/pytorch_model.bin": "7ad24338d844fb95985486eb1a464e32d229f6d7a03c9abe60f978bacf3f816e",
        },
    ),
    # Bumped by: mrveiss, 2026-10-24, via the procedure in this module's docstring (#19430).
    # The semantic chunker's sentence model and its two fallbacks, code-pinned by owner decision
    # (2026-10-24): no config override; utils/semantic_chunker_base.py holds the names.
    "sentence-transformers/all-MiniLM-L6-v2": PinnedModel(
        repo_id="sentence-transformers/all-MiniLM-L6-v2",
        revision="1110a243fdf4706b3f48f1d95db1a4f5529b4d41",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "pytorch_model.bin": "c3a85f238711653950f6a79ece63eb0ea93d76f6a6284be04019c53733baf256",
            # pragma: allowlist nextline secret
            "model.safetensors": "53aa51172d142c89d9012cce15ae4d6cc0ca6895895114379cacb4fab128d9db",
        },
    ),
    "sentence-transformers/all-mpnet-base-v2": PinnedModel(
        repo_id="sentence-transformers/all-mpnet-base-v2",
        revision="e8c3b32edf5434bc2275fc9bab85f82640a19130",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "78c0197b6159d92658e319bc1d72e4c73a9a03dd03815e70e555c5ef05615658",
            # pragma: allowlist nextline secret
            "pytorch_model.bin": "a8fd120b1a0032e70ff3d4b8ab8e46a6d01c2cb08ffe7c007a021c1788928146",
        },
    ),
    "sentence-transformers/all-MiniLM-L12-v2": PinnedModel(
        repo_id="sentence-transformers/all-MiniLM-L12-v2",
        revision="a50ef00143b4d5391434df20ae11632588ac25be",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "d2d541e5f101695ae495eacd867a8d025ecfe8f9674fb23aa6cf93cdb60a5542",
            # pragma: allowlist nextline secret
            "pytorch_model.bin": "54609dea3ff88f3167f049eeadbfe780b1173a3117bfac862134ebcd8ce33661",
        },
    ),
    # Bumped by: mrveiss, 2026-10-27, via the procedure in this module's docstring (#19355).
    # The KB reranker's cross-encoder, code-pinned by the same owner decision as the chunker's
    # models (2026-10-24): no config override; ResultReranker.MODEL_NAME holds the name. The Hub
    # renamed the repo from ``ms-marco-MiniLM-L-6-v2``; this is the canonical id its API returns.
    "cross-encoder/ms-marco-MiniLM-L6-v2": PinnedModel(
        repo_id="cross-encoder/ms-marco-MiniLM-L6-v2",
        revision="233902d25c440f23af6f7d6e94d2946bac0bee0a",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "model.safetensors": "821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae",
            # pragma: allowlist nextline secret
            "pytorch_model.bin": "3ae17b87eda3d184502a821fddff43d82feb7c206f665a851c491ec715b497ed",
        },
    ),
    # Bumped by: mrveiss, 2026-12-19, via the procedure in this module's docstring (#23316).
    # The TTS worker's optional audio watermark. AudioSeal code and weights: MIT (upstream README 2024-04-02
    # 'full MIT license (including the license for the model weights)'; HF card license: mit). The worker
    # cannot import this module, so ``tts-watermark.py.j2`` carries copies of these values; a repo test
    # asserts they are equal.
    "facebook/audioseal": PinnedModel(
        repo_id="facebook/audioseal",
        revision="3c19eba53390776cf2cc9ed5f6c9ac67ce72ecba",  # pragma: allowlist secret
        weight_digests={
            # pragma: allowlist nextline secret
            "generator_base.pth": "7a845b5fbe9364a63a3909d8ab3fe064d13a76ae4c2e983573e08c69b7b51748",
            # pragma: allowlist nextline secret
            "detector_base.pth": "8a78e8a83584113523e161fc599fcab10fd0e94c04d2eb9d2fa1e9ec91ab69d9",
        },
    ),
}


def get_pinned_revision(repo_id: str) -> str:
    """The exact commit SHA to pass as ``revision=`` for *repo_id*.

    Raises :class:`KeyError` for an unregistered model -- deliberately, so a
    new call site cannot silently load an unpinned model by omission. Add the
    model to ``_REGISTRY`` first, via this module's docstring procedure.
    """
    try:
        return _REGISTRY[repo_id].revision
    except KeyError:
        raise KeyError(
            f"{repo_id!r} is not in the pinned-model registry (autobot_shared/pinned_model_registry.py). "
            "Add it there before loading it -- see the module docstring for how to obtain a real pin."
        ) from None


def pinned_weight_files(repo_id: str) -> tuple[str, ...]:
    """The weight filenames *repo_id* is pinned with, so a pre-fetch downloads those and not every format (#19869)."""
    get_pinned_revision(repo_id)  # the one KeyError, for an unregistered id
    return tuple(_REGISTRY[repo_id].weight_digests)


@dataclass(frozen=True)
class PinnedFile:
    """One file of a downloadable model: its size at the pin, and its sha256 where one is pinned."""

    name: str
    size: int
    sha256: str | None = None


def downloadable_files(repo_id: str) -> tuple[PinnedFile, ...]:
    """Every file of *repo_id* to download, the weights last; empty when the registry has no sizes for it."""
    get_pinned_revision(repo_id)
    pinned = _REGISTRY[repo_id]
    digests = {**pinned.load_file_digests, **pinned.weight_digests}
    files = [PinnedFile(name, size, digests.get(name)) for name, size in pinned.file_sizes.items()]
    return tuple(sorted(files, key=lambda item: (item.name in pinned.weight_digests, item.name)))


def pinned_license(repo_id: str) -> str:
    get_pinned_revision(repo_id)
    return _REGISTRY[repo_id].license


def file_matches_pin(path: Path, pinned: PinnedFile) -> bool:
    """True when *path* holds *pinned*: its size, and its sha256 where one is pinned. BLOCKING."""
    if not path.is_file() or path.stat().st_size != pinned.size:
        return False
    return pinned.sha256 is None or _sha256_file(path) == pinned.sha256


def cached_snapshot(repo_id: str) -> str | None:
    """The local directory holding every weight and load file of *repo_id* at its pin, else None; no network.

    A partly downloaded model is None: the hub puts a file in the snapshot only once it is complete.
    """
    try:
        from huggingface_hub import try_to_load_from_cache  # noqa: PLC0415 -- optional/heavy at import time
    except ImportError:
        return None
    revision = get_pinned_revision(repo_id)
    names = (*_REGISTRY[repo_id].weight_digests, *_REGISTRY[repo_id].load_files)
    paths = [try_to_load_from_cache(repo_id, name, revision=revision) for name in names]
    if not paths or not all(isinstance(path, str) for path in paths):
        return None
    return str(Path(paths[0]).parent)


def pinned_revision_kwargs(model_ref: str) -> dict[str, str]:
    """``{"revision": <pin>}`` when *model_ref* is registered here, else ``{}``.

    For the call sites that take a **caller-supplied** model name rather than a
    fixed repo id -- ``llm_shared/optimization/layer_inference.py`` and
    ``model_inspector.py``, whose ``model_name`` reaches them from a routing
    request and may equally be a local path or a provider-specific tag that is
    not a Hub repo id at all. :func:`get_pinned_revision` raises for those by
    design, so a fixed call site cannot omit a pin by accident; this function
    is the deliberate soft counterpart for the dynamic ones.

    What it is NOT: a second registry, and not a claim that the dynamic sites
    are pinned. ``{}`` means *this name is not registered*, the load resolves
    against the mutable default branch exactly as before, and the call site
    keeps its ``# nosec B615`` for that reason -- an honest suppression over a
    real residual gap, which #13034 tracks as remaining scope (see
    ``docs/developer/MODEL_REVISION_PINNING.md``). Returning ``{}`` silently
    while *dropping* the suppression is the shape this deliberately avoids: it
    would read as safe and load whatever the hub serves today.
    """
    pinned = _REGISTRY.get(model_ref)
    if pinned is None:
        return {}
    return {"revision": pinned.revision}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_cached_model(repo_id: str, *, cache_dir: str | None = None) -> None:
    """Verify the locally-cached weights for *repo_id*'s pinned revision.

    Call this AFTER ``from_pretrained(repo_id, revision=get_pinned_revision(repo_id))``
    has run, so the file is already in the local HuggingFace cache. Checks
    whichever of the registered filenames the cache actually has -- see
    :class:`PinnedModel`. Raises :class:`ModelIntegrityError` if none of the
    registered files were found in the cache (verification could not run at
    all -- treated as a failure, not a pass, since "nothing to check" is not
    the same guarantee as "checked and matched") or if a found file's digest
    does not match. A no-op for a :attr:`PinnedModel.no_weight_files` entry --
    there is nothing to hash by design, not by omission (#17087).
    """
    from huggingface_hub import try_to_load_from_cache  # noqa: PLC0415 -- optional/heavy at import time

    pinned = _REGISTRY.get(repo_id)
    if pinned is None:
        raise KeyError(f"{repo_id!r} is not in the pinned-model registry; nothing to verify against")

    if pinned.no_weight_files:
        logger.info("%s has no weight files of its own; revision pin only, nothing to verify", repo_id)
        return

    checked_any = False
    for filename, expected_digest in pinned.weight_digests.items():
        local_path = try_to_load_from_cache(repo_id, filename, revision=pinned.revision, cache_dir=cache_dir)
        if not isinstance(local_path, str):
            continue  # not cached under this filename -- from_pretrained used a different one
        checked_any = True
        actual_digest = _sha256_file(Path(local_path))
        if actual_digest != expected_digest:
            raise ModelIntegrityError(
                f"{repo_id!r} revision {pinned.revision}: {filename} sha256 mismatch -- "
                f"expected {expected_digest}, got {actual_digest}. Refusing to load a model whose "
                "weights do not match the pinned digest."
            )
        logger.info("Verified %s (%s) against pinned digest", repo_id, filename)

    if not checked_any:
        raise ModelIntegrityError(
            f"{repo_id!r} revision {pinned.revision}: none of the registered weight files "
            f"({sorted(pinned.weight_digests)}) were found in the local cache -- verification did not "
            "run. Refusing to treat an unverified download as safe."
        )
    _verify_load_files(pinned, cache_dir)


def _verify_load_files(pinned: PinnedModel, cache_dir: str | None) -> None:
    """Every load file with a pinned sha256 must be cached and match it (#24022)."""
    from huggingface_hub import try_to_load_from_cache  # noqa: PLC0415 -- optional/heavy at import time

    for filename, expected_digest in pinned.load_file_digests.items():
        local_path = try_to_load_from_cache(pinned.repo_id, filename, revision=pinned.revision, cache_dir=cache_dir)
        if not isinstance(local_path, str) or _sha256_file(Path(local_path)) != expected_digest:
            raise ModelIntegrityError(
                f"{pinned.repo_id!r} revision {pinned.revision}: {filename} is missing or does not match its "
                "pinned sha256. Refusing to load it."
            )


def load_verified(repo_id: str, *loaders: Callable[[str], T]) -> tuple[T, ...]:
    """Call each of *loaders* with ``repo_id``'s pinned revision, then verify the
    cached weights once, returning each loader's result in order.

    Centralizes the load-verify-then-assign shape #17124 put at every
    ``from_pretrained`` call site after a fail-open bug: assigning to ``self.*``
    before ``verify_cached_model`` ran left a tampered model reachable when a
    caller's broad ``except`` swallowed the raised :class:`ModelIntegrityError`.
    Raising here happens before any result is returned, so a caller that only
    assigns from this function's return value can't end up with a partial,
    unverified assignment.
    """
    revision = get_pinned_revision(repo_id)
    if Path(repo_id).exists():
        # Loaders such as CrossEncoder / SentenceTransformer load a local path in preference to the
        # Hub id; a same-named directory under the working directory would run unverified weights
        # while the check below verified the cache. Fail closed before any load (#19355 review).
        raise ModelIntegrityError(f"{repo_id!r} names an existing local path; refusing to shadow the pinned model")
    results = tuple(loader(revision) for loader in loaders)
    verify_cached_model(repo_id)
    return results
