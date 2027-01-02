#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# One PING with the tracker's own settings, for either kind of installation (#19389). It only reads:
# no service is started or stopped.

cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

if [ -f redis.env ]; then
    # Scripted installation: exactly what the service reads. Nothing this shell exports may override it.
    unset REDIS_PASSWORD REDIS_USERNAME "${!AUTOBOT_REDIS_@}" "${!AUTOBOT_TLS_@}" "${!MCP_TRACKER_@}"
    set -a
    # shellcheck source=/dev/null
    . ./redis.env || exit 1
    set +a
else
    # Manual installation: install.sh wrote no redis.env, so derive the settings from the shared ones.
    # shellcheck source=/dev/null
    . ./redis-env.sh || exit 1
fi

if node -e "require('./connection.cjs').pingRedis(require('redis').createClient).catch((e) => { console.error(e.message); process.exit(1); })"; then
    echo "Redis connection successful"
else
    echo "Redis connection failed"
    exit 1
fi
