# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Shared field types for the ECL pipeline models.

Issue #22933: ``model_config(json_encoders=...)`` is deprecated in Pydantic v2.
``IsoDatetime`` carries the same JSON output (``datetime.isoformat()``) on the
field type itself, so every pipeline model serialises timestamps one way.
UUIDs already serialise to ``str`` in JSON mode, which is what ``UUID: str`` did.
"""

from datetime import datetime
from typing import Annotated

from pydantic import PlainSerializer

IsoDatetime = Annotated[
    datetime,
    PlainSerializer(datetime.isoformat, return_type=str, when_used="json"),
]
