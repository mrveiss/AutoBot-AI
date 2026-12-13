# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Request-header names that carry integration credentials (#22637).

A credential in a query string lands in access logs, proxies and browser
history. The integration routes read it from these headers instead, so it
never appears in a URL. Header values are never logged.
"""

from typing import Annotated

from fastapi import Header

HEADER_PAT = "X-Integration-Token"  # pragma: allowlist secret
HEADER_API_KEY = "X-Integration-Api-Key"  # pragma: allowlist secret
HEADER_APP_KEY = "X-Integration-App-Key"  # pragma: allowlist secret
HEADER_CREDENTIALS = "X-Integration-Credentials"  # pragma: allowlist secret
HEADER_API_SIGNING_KEY = "X-Integration-Api-Secret"  # pragma: allowlist secret

# Shared annotated parameters for routers that take one credential per header.
PatHeader = Annotated[str, Header(alias=HEADER_PAT)]
OptionalPatHeader = Annotated[str | None, Header(alias=HEADER_PAT)]
OptionalApiKeyHeader = Annotated[str | None, Header(alias=HEADER_API_KEY)]
OptionalApiSecretHeader = Annotated[str | None, Header(alias=HEADER_API_SIGNING_KEY)]
