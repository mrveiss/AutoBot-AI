# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Image work behind the Desktop's OCR and template matching, apart from the routes of ``api.vnc_manager``."""

import base64
from pathlib import Path
from typing import Dict


def _ocr_png_file(tmp_path: str, image_data: bytes, region) -> str:
    """Write, decode and OCR a PNG. Blocking — call via asyncio.to_thread."""
    import pytesseract
    from PIL import Image

    Path(tmp_path).write_bytes(image_data)
    # Image.open takes no `encoding` kwarg — passing one raised TypeError and
    # made every OCR call fail (found while fixing #13208).
    image = Image.open(tmp_path)
    image = _crop_to_region(image, region)
    return pytesseract.image_to_string(image)


def _crop_to_region(image, region):
    """Crop *image* to *region* when a complete x/y/width/height box is given."""
    if not region or not all(k in region for k in ("x", "y", "width", "height")):
        return image
    box = (
        region["x"],
        region["y"],
        region["x"] + region["width"],
        region["y"] + region["height"],
    )
    return image.crop(box)


def _decode_images_for_matching(screen_b64: str, template_b64: str) -> tuple:
    """Helper for vnc_find_image. Ref: #1088.

    Decode base64 image data and convert to cv2 arrays.

    Args:
        screen_b64: Base64-encoded screenshot PNG
        template_b64: Base64-encoded template PNG

    Returns:
        Tuple of (screen_img, template_img). Either value is None on decode failure.
    """
    import cv2
    import numpy as np

    screen_data = base64.b64decode(screen_b64)
    template_data = base64.b64decode(template_b64)

    screen_array = np.frombuffer(screen_data, dtype=np.uint8)
    template_array = np.frombuffer(template_data, dtype=np.uint8)

    decoded = (cv2.imdecode(arr, cv2.IMREAD_COLOR) for arr in (screen_array, template_array))
    # opencv 5.1 returns an empty array, not None, for a failed decode (#22721)
    return tuple(None if img is None or img.size == 0 else img for img in decoded)


def _build_match_result(max_val: float, max_loc: tuple, template_img, threshold: float) -> Dict[str, object]:
    """Helper for vnc_find_image. Ref: #1088.

    Build found/not-found response dict from template matching values.

    Args:
        max_val: Best match confidence value from minMaxLoc
        max_loc: Top-left corner of best match location
        template_img: cv2 image used as the template
        threshold: Minimum confidence required to report a match

    Returns:
        Response dict with found, x, y, confidence, and message keys.
    """
    if max_val >= threshold:
        template_h, template_w = template_img.shape[:2]
        center_x = max_loc[0] + template_w // 2
        center_y = max_loc[1] + template_h // 2
        return {
            "status": "success",
            "found": True,
            "x": center_x,
            "y": center_y,
            "confidence": float(max_val),
            "message": "Template found",
        }
    return {
        "status": "success",
        "found": False,
        "confidence": float(max_val),
        "message": f"Template not found (best match: {max_val:.2f} < {threshold})",
    }
