# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A failed opencv read or decode is treated as missing on opencv 4 (None) and 5.1 (empty array) (#22721)."""

import base64
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from api.vnc_image_tools import _decode_images_for_matching
from computer_vision.classifiers import TemplateMatchingEngine

EMPTY = np.empty((0, 0), dtype=np.uint8)
PIXEL = np.zeros((2, 2), dtype=np.uint8)


@pytest.mark.parametrize("failed", [None, EMPTY], ids=["opencv4_none", "opencv51_empty"])
def test_a_failed_template_read_is_none(tmp_path, failed):
    engine = TemplateMatchingEngine(templates_dir=tmp_path / "missing")
    cv2 = SimpleNamespace(imread=lambda *_: failed, IMREAD_GRAYSCALE=0)
    assert engine._load_template_image(cv2, "t", "t.png") is None


def test_a_good_template_read_is_kept(tmp_path):
    engine = TemplateMatchingEngine(templates_dir=tmp_path / "missing")
    cv2 = SimpleNamespace(imread=lambda *_: PIXEL, IMREAD_GRAYSCALE=0)
    assert engine._load_template_image(cv2, "t", "t.png") is PIXEL


@pytest.mark.parametrize("failed", [None, EMPTY], ids=["opencv4_none", "opencv51_empty"])
def test_a_failed_decode_is_none_for_both_images(monkeypatch, failed):
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(imdecode=lambda *_: failed, IMREAD_COLOR=1))
    blob = base64.b64encode(b"not an image").decode()
    assert _decode_images_for_matching(blob, blob) == (None, None)
