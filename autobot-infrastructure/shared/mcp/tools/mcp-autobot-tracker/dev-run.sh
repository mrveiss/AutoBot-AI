#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/../../../scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../../../scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

source "$SCRIPT_DIR/redis-env.sh" || exit 1
echo "Running AutoBot MCP Tracker in development mode..."
export NODE_ENV=development
npm run dev
