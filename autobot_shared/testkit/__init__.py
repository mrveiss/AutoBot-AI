# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Test-support helpers shared by every component's tests and scripts (#22192).

Lives under ``testkit`` so the double-load guard's first-party discovery treats it as test support:
the by-path loader removes the entry it registered, which a runtime module must never do.
"""
