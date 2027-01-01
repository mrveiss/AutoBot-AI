# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the verifier of a secrets-store backup tolerates, declared once (#18281, #24267).

The main backend refuses a proposal on these; the SLM tells them to its pages, so that a page offers
no backup that will be refused later.
"""

#: Tolerated SLM-vs-backend clock difference before a completion time "in the future" is distrusted.
SECRETS_BACKUP_CLOCK_SKEW_S = 120
