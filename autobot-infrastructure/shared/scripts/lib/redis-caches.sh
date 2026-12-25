#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The one place a shell script empties the Redis caches (#23855). Source it after ssot-config.sh,
# which provides autobot_redis_db and the connection settings. Source this file -- do not execute it.

# The databases a cache clear may flush: only real caches (owner decision 2026-10-25, #19365). The same
# names as _CLEARABLE_DATABASE_NAMES in autobot-backend/api/cache_redis_databases.py, pinned by
# repo_tests/cache_scripts_flush_only_caches_23855_test.py. Every other database holds data.
AUTOBOT_REDIS_CACHE_NAMES="cache analytics"

# clear_redis_caches -- flush each cache database on the configured Redis host; non-zero if one was not flushed.
clear_redis_caches() {
    local name number reply failed=0
    local -a client=(redis-cli -h "${AUTOBOT_REDIS_HOST}" -p "${AUTOBOT_REDIS_PORT}")
    if [ -n "${AUTOBOT_REDIS_PASSWORD:-}" ]; then
        local -x REDISCLI_AUTH="${AUTOBOT_REDIS_PASSWORD}"
        client+=(--user "${AUTOBOT_REDIS_USERNAME:-default}")
    fi
    for name in ${AUTOBOT_REDIS_CACHE_NAMES}; do
        number="$(autobot_redis_db "$name")" || number=""
        # An empty number would reach redis-cli as database 0, which holds the main data.
        if [[ ! "$number" =~ ^[0-9]+$ ]]; then
            echo "❌ Redis '$name' database: number unknown, not flushed"
            failed=1
            continue
        fi
        # redis-cli exits 0 on a refused command, so the reply is what says it worked.
        reply="$("${client[@]}" -n "$number" FLUSHDB 2>&1)" || true
        if [ "$reply" = "OK" ]; then
            echo "✅ Redis '$name' database cleared"
        else
            echo "⚠️  Redis '$name' database not cleared: $reply"
            failed=1
        fi
    done
    return "$failed"
}
