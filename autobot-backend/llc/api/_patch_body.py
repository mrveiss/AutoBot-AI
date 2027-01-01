# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""The one meaning of a PATCH body in the portfolio, program, project and sprint routes (#17694).

A field that is left out stays as it is. A field sent as ``null`` is cleared. The routes used to
drop every ``null``, so a target date, once set, could never be removed. A column that cannot be
empty refuses ``null`` with a 422, where writing it would have failed at the database with a 500.
"""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


class PatchBody(BaseModel):
    """Base of a PATCH request body; ``apply_to`` writes exactly what the caller sent."""

    #: Fields whose column is NOT NULL.
    not_nullable: ClassVar[frozenset[str]] = frozenset({"name", "status"})

    # The status columns are typed as strings, so a row is given the value and not the enum member.
    model_config = ConfigDict(use_enum_values=True)

    @model_validator(mode="after")
    def _refuse_clearing_a_required_field(self) -> "PatchBody":
        cleared = sorted(f for f in self.model_fields_set & self.not_nullable if getattr(self, f) is None)
        if cleared:
            raise ValueError(f"cannot be cleared: {', '.join(cleared)}")
        return self

    def apply_to(self, row: Any, *, skip: frozenset[str] = frozenset()) -> None:
        """Set every field the caller sent, ``null`` included, on *row*; those in *skip* are written elsewhere."""
        for field, value in self.model_dump(exclude_unset=True, exclude=set(skip)).items():
            setattr(row, field, value)
