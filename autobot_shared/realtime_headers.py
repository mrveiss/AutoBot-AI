# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response headers of the realtime voice handshake (#17736).

The browser reads them, so the route that sets them and the CORS setup that exposes them share these names.
"""

REALTIME_SESSION_ID_HEADER = "X-Realtime-Session-Id"
REALTIME_PROVIDER_HEADER = "X-Realtime-Provider"
