# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What kind of device a name stands for (#24468).

OpenVINO lists one GPU as ``GPU`` and several as ``GPU.0``, ``GPU.1`` and so on. The worker and its GUI both ask here,
so this module imports nothing of either. The name shown stays the exact one.
"""

from typing import List

#: The worker's names for a GPU reached without OpenVINO.
_GPU_PROVIDER_NAMES = ("DirectML", "CUDA")


def device_kind(name: str | None) -> str | None:
    """``NPU``, ``GPU`` or ``CPU`` for *name*: ``GPU.1`` is a GPU, and so are ``DirectML`` and ``CUDA``."""
    if not name:
        return None
    kind = name.split(".", 1)[0]
    return "GPU" if kind in _GPU_PROVIDER_NAMES else kind


def listed_device(wanted: str | None, listed: List[str]) -> str | None:
    """The device of *listed* that *wanted* names: that one, or the first of that kind for a name without a number."""
    if wanted in listed:
        return wanted
    return next((device for device in listed if wanted == device_kind(device)), None)
