# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Who may read an entry that a signed-in person adds by hand (#24012).

A visibility that needs a list of people, groups or an organisation is not offered, because the upload form
collects none of those yet. Used by ``api.schemas_knowledge``, which is where callers import the requests.
"""

from typing import Literal

from pydantic import BaseModel, Field


class EntryAccessChoice(BaseModel):
    """The two access choices of the upload form."""

    access_level: Literal["user", "system", "general", "autobot"] = Field(
        default="user", description="Kind of knowledge; everyone may read 'general' and 'autobot'"
    )
    visibility: Literal["private", "system"] | None = Field(
        default=None, description="Who may read it; by default only its owner, or everyone if the access level says so"
    )
