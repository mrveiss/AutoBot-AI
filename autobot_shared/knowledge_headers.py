# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Response headers of the knowledge routes that the browser reads (#23753).

The route that sets them and the CORS setup that exposes them share these names.
"""

#: Why a fetched page was not stored: a fixed sentence of ``security.withheld_notices``, never page text.
NOT_INDEXED_REASON_HEADER = "X-Not-Indexed-Reason"
