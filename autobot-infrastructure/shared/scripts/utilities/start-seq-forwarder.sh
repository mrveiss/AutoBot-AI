#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Start Seq Log Forwarder for AutoBot

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
# Loads the installation's .env, so the forwarder sees AUTOBOT_LOG_VIEWER_URL (#23856).
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

echo "🚀 Starting Seq Log Forwarder..."

# (#15127) This used to `pip install aiohttp` into whichever interpreter
# happened to be first on PATH -- a log-forwarding helper must not mutate the
# environment it is run in. Fail closed and say what is missing instead.
if ! python3 -c "import aiohttp" 2>/dev/null; then
    echo "❌ Error: aiohttp is not importable by $(command -v python3)" >&2
    echo "   Install it in the environment you run this from, e.g." >&2
    echo "   python3 -m pip install aiohttp" >&2
    exit 1
fi

# (#15127) FORWARDER lives one level up, in the scripts root. The old
# `python3 scripts/seq_log_forwarder.py` resolved against the `cd` on line 7 to
# `utilities/scripts/seq_log_forwarder.py`, which has never existed -- so this
# script could not start a forwarder from any directory.
FORWARDER="${SCRIPT_DIR}/../seq_log_forwarder.py"
if [ ! -f "${FORWARDER}" ]; then
    echo "❌ Error: log forwarder not found at ${FORWARDER}" >&2
    exit 1
fi

echo "✅ Starting log forwarder..."
echo "   Forwarder: ${FORWARDER}"
echo ""

# The forwarder names Seq's address, and stops when nothing answers there.
if ! python3 "${FORWARDER}" --tail-and-forward; then
    echo "❌ Error: the log forwarder stopped, see the message above" >&2
    echo "   If Seq is not running, start it with: docker-compose up -d seq" >&2
    exit 1
fi
