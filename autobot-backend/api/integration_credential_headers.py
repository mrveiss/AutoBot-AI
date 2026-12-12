# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""Request-header names that carry integration credentials (#22637).

A credential in a query string lands in access logs, proxies and browser
history. The integration routes read it from these headers instead, so it
never appears in a URL. Header values are never logged.
"""

HEADER_PAT = "X-Integration-Token"  # pragma: allowlist secret
HEADER_API_KEY = "X-Integration-Api-Key"  # pragma: allowlist secret
HEADER_APP_KEY = "X-Integration-App-Key"  # pragma: allowlist secret
HEADER_CREDENTIALS = "X-Integration-Credentials"  # pragma: allowlist secret
