#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Build the ten non-English SLM locale files (untracked, #22744) from en.json and autobot-frontend's locales.
# Needs Python >= 3.14; set AUTOBOT_PYTHON to pick the interpreter (default: python3 on PATH).
set -eu
cd "$(dirname "$0")/.."
exec "${AUTOBOT_PYTHON:-python3}" ../scripts/lift_locale_translations.py --repo-root .. --app autobot-slm-frontend/src/locales
