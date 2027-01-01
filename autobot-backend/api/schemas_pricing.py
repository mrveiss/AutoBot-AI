# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Request models for the admin pricing API (GH#6480).

Moved out of ``api/admin_pricing.py`` unchanged, so the OpenAPI schema and the
generated frontend types stay identical (#16229).
"""

from pydantic import BaseModel, Field


class PricingOverrideRequest(BaseModel):
    input_per_1m: float = Field(..., gt=0, description="Input cost per 1M tokens (USD)")
    output_per_1m: float = Field(..., gt=0, description="Output cost per 1M tokens (USD)")
    # An optional rate left out is not stored; the price list's is used when the price is read
    cache_read_per_1m: float | None = Field(None, ge=0)
    cache_write_per_1m: float | None = Field(None, ge=0)
    # Realtime audio tokens (#16326); left out, usage of that kind has no price rather than the text price
    audio_input_per_1m: float | None = Field(None, gt=0)
    audio_output_per_1m: float | None = Field(None, gt=0)
    audio_cache_read_per_1m: float | None = Field(None, ge=0)
