# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#23757: say whether torch, torchvision, torchaudio and torchcodec in this venv are one fitting build.

Arguments: the constraints file that pins them, and the CUDA package index. One line comes out, starting with
"fits" or "differs" and naming the four installed versions, followed by "vllm installed" when vLLM is in the
venv. Fitting means the pinned version of each, all built for the CUDA the index is named for (or, for an index
not named that way, the CUDA torch was built for).
"""

import re
import sys
from importlib import metadata

_NAMES = ("torch", "torchvision", "torchaudio", "torchcodec")


def _installed(name: str) -> str:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return ""


def main(constraints: str, index_url: str) -> None:
    with open(constraints, encoding="utf-8") as handle:
        pins = dict(re.findall(r"^[ \t]*(torch\w*)==([^\s#;]+)", handle.read(), re.MULTILINE))
    found = {name: _installed(name) for name in _NAMES}
    named = re.search(r"(cu\d+)/*$", index_url)
    build = named.group(1) if named else found["torch"].partition("+")[2]
    fits = build.startswith("cu") and all(found[name].partition("+")[::2] == (pins.get(name), build) for name in _NAMES)
    versions = ", ".join(f"{name} {found[name] or 'not installed'}" for name in _NAMES)
    vllm = "; vllm installed" if _installed("vllm") else ""  # vLLM pins another torch: the caller leaves it
    sys.stdout.write(f"{'fits' if fits else 'differs'}: {versions}{vllm}\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
