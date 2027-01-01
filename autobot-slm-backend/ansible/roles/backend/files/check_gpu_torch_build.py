# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23757: say whether torch, torchvision, torchaudio and torchcodec in this venv are one fitting build.

Arguments: the constraints file that pins them, the CUDA package index, and the file beside the venv that names a
build refused here. One line comes out, starting with "fits" or "differs" and naming the four installed versions.
Fitting means the pinned version of each, all built for the CUDA the index is named for (or, for an index not
named that way, the CUDA torch was built for), and torch, torchvision and torchaudio importing: metadata
outlives a lost library. torchcodec that does not import is only said: it needs the system's FFmpeg libraries,
which no reinstall brings. "refused here" follows when the wanted build is the refused one, and "vllm installed"
when vLLM is in the venv.

With a fourth argument, the reason, it records the wanted build as refused instead of answering.
"""

import contextlib
import importlib
import re
import sys
from importlib import metadata

_NAMES = ("torch", "torchvision", "torchaudio", "torchcodec")


def _installed(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def _import_failure(name: str) -> str:
    """Why *name* does not import, or ''. What an import prints goes to stderr, not into the answer."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            importlib.import_module(name)
    except Exception as error:  # a missing shared library raises OSError or RuntimeError, not ImportError
        first = (str(error).strip().splitlines() or [""])[0][:160]
        return f"{name} does not import ({type(error).__name__}: {first})"
    return ""


def _one_build(found: dict[str, str], pins: dict[str, str], index_url: str) -> bool:
    """The pinned version of each, all with the label of the CUDA wanted."""
    named = re.search(r"(cu\d+)/*$", index_url)
    build = named.group(1) if named else found["torch"].partition("+")[2]
    if not all(found[name].partition("+")[::2] == (pins.get(name), build) for name in _NAMES):
        return False
    if build.startswith("cu"):
        return True
    # An index that labels nothing: only torch itself says whether it was built for CUDA.
    with contextlib.redirect_stdout(sys.stderr):
        try:
            return not named and bool(importlib.import_module("torch").version.cuda)
        except Exception:
            return False


def _refusal(marker: str, wanted: str) -> str:
    """The note for a build already refused here, or '' when the wanted build is another one."""
    try:
        with open(marker, encoding="utf-8") as handle:
            build, _, reason = handle.read().partition("\n")
    except OSError:
        return ""
    if build != wanted:
        return ""
    return f"refused here on an earlier run ({reason.strip()}); a role run of the backend tries again"


def main(constraints: str, index_url: str, marker: str = "", reason: str = "") -> None:
    with open(constraints, encoding="utf-8") as handle:
        pins = dict(re.findall(r"^[ \t]*(torch\w*)==([^\s#;]+)", handle.read(), re.MULTILINE))
    wanted = " ".join([index_url, *(f"{name}=={pins.get(name)}" for name in _NAMES)])
    if reason:
        with open(marker, "w", encoding="utf-8") as handle:
            handle.write(f"{wanted}\n{' '.join(reason.split())}\n")
        return
    found = {name: _installed(name) for name in _NAMES}
    fits = _one_build(found, pins, index_url)
    # Also where another of them differs: pip would take an installed build of the pinned version as done.
    broken = next(filter(None, (_import_failure(name) for name in _NAMES[:3] if found[name])), "")
    fits = fits and not broken
    codec = _import_failure("torchcodec") if found["torchcodec"] else ""
    notes = [broken, f"{codec}; check the system's FFmpeg libraries" if codec else ""]
    notes.append("" if fits else _refusal(marker, wanted))
    notes.append("vllm installed" if _installed("vllm") else "")  # vLLM pins another torch: the caller leaves it
    versions = ", ".join(f"{name} {found[name] or 'not installed'}" for name in _NAMES)
    sys.stdout.write("; ".join([f"{'fits' if fits else 'differs'}: {versions}", *filter(None, notes)]) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:])
