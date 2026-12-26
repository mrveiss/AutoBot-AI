#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/../../../scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../../../scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

echo "Running AutoBot MCP Tracker in development mode..."
export NODE_ENV=development
export REDIS_HOST="${AUTOBOT_REDIS_HOST}"
export REDIS_PORT="${AUTOBOT_REDIS_PORT:-6379}"
npm run dev
