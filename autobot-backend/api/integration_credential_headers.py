# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Request-header names that carry integration credentials (#22637).

A credential in a query string lands in access logs, proxies and browser
history. The integration routes read it from these headers instead, so it
never appears in a URL. Header values are never logged.

The CI/CD and cloud routes take no credential at all: ``X-Credential-Ref`` names a vault
secret instead (#22637, owner decision 2026-12-14; see ``integration_credential_ref``).
"""

from typing import Annotated

from fastapi import Header

HEADER_PAT = "X-Integration-Token"  # pragma: allowlist secret
HEADER_API_KEY = "X-Integration-Api-Key"  # pragma: allowlist secret
HEADER_APP_KEY = "X-Integration-App-Key"  # pragma: allowlist secret

#: The one header that names a vault secret holding an integration's credentials (the name, never the value).
HEADER_CREDENTIAL_REF = "X-Credential-Ref"  # pragma: allowlist secret
#: A secret is usable by an integration route only when it carries the tag ``integration:<kind>``.
INTEGRATION_SCOPE_PREFIX = "integration:"
KIND_CICD = "cicd"
KIND_CLOUD = "cloud"

# Shared annotated parameters for routers that take one credential per header.
PatHeader = Annotated[str, Header(alias=HEADER_PAT)]
OptionalPatHeader = Annotated[str | None, Header(alias=HEADER_PAT)]
