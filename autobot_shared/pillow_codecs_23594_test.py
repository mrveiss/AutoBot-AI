# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Pillow is a full-codec build with the CVE-2026-137940 fix (#23594).

The pinned upstream nightly wheel bundles every codec the PyPI release does. A source build would
silently drop whichever codec lacks its -dev headers, so each one our code or the file categoriser
relies on is asserted here: PNG and JPEG output (media/image/pipeline.py), zlib, FreeType text
(ImageFont), WebP and TIFF input, and LittleCMS colour management.
"""

from __future__ import annotations

import pytest
from packaging.version import Version
from PIL import __version__ as pillow_version
from PIL import features

_CODECS = ("zlib", "jpg", "freetype2", "webp", "libtiff", "littlecms2")


def test_pillow_carries_the_cve_fix_release_line() -> None:
    """13.0.0 is the last affected release (GHSA-rr9w-vmjp-9cg9)."""
    assert Version(pillow_version) > Version("13.0.0")


@pytest.mark.parametrize("codec", _CODECS)
def test_codec_is_available(codec: str) -> None:
    assert features.check(codec), f"Pillow {pillow_version} lacks the {codec} codec"
