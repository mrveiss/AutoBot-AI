#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Where the tracker finds Redis, from the shared settings (#19389). Source it, do not run it.
# The endpoint comes from ssot-config.sh and the numbers from redis-databases.yaml.

_TRACKER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$_TRACKER_DIR/../../../scripts/lib/ssot-config.sh" || {
    echo "FATAL: $_TRACKER_DIR/../../../scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

MCP_TRACKER_REDIS_DB="$(autobot_redis_db mcp_tracker)" &&
    MCP_TRACKER_REDIS_KNOWLEDGE_DB="$(autobot_redis_db knowledge)" &&
    MCP_TRACKER_REDIS_MAIN_DB="$(autobot_redis_db main)" &&
    MCP_TRACKER_REDIS_AUDIT_DB="$(autobot_redis_db audit)" || {
    echo "FATAL: the tracker's Redis database numbers could not be read from redis-databases.yaml" >&2
    return 1 2>/dev/null || exit 1
}
# The same precedence as the platform's Redis client: the bare name first.
AUTOBOT_REDIS_HOST="${REDIS_HOST:-${AUTOBOT_REDIS_HOST:-}}"
AUTOBOT_REDIS_PORT="${REDIS_PORT:-${AUTOBOT_REDIS_PORT:-}}"
AUTOBOT_REDIS_PASSWORD="${REDIS_PASSWORD:-${AUTOBOT_REDIS_PASSWORD:-}}"
AUTOBOT_REDIS_USERNAME="${REDIS_USERNAME:-${AUTOBOT_REDIS_USERNAME:-}}"

# Where the tracker reads logs and data, and where the installer creates them: stated here only.
MCP_TRACKER_PROJECT_ROOT="$PROJECT_ROOT"
MCP_TRACKER_LOG_DIR="$PROJECT_ROOT/data/logs"

# Every setting the tracker reads, without the password.
TRACKER_SETTINGS=(
    AUTOBOT_REDIS_HOST AUTOBOT_REDIS_PORT AUTOBOT_REDIS_USERNAME
    AUTOBOT_REDIS_TLS_ENABLED AUTOBOT_REDIS_TLS_PORT
    AUTOBOT_TLS_CA_PATH AUTOBOT_TLS_CERT_PATH AUTOBOT_TLS_KEY_PATH
    MCP_TRACKER_REDIS_DB MCP_TRACKER_REDIS_KNOWLEDGE_DB MCP_TRACKER_REDIS_MAIN_DB MCP_TRACKER_REDIS_AUDIT_DB
    MCP_TRACKER_PROJECT_ROOT MCP_TRACKER_LOG_DIR
)
export "${TRACKER_SETTINGS[@]}" AUTOBOT_REDIS_PASSWORD

# tracker_write_env_file FILE -- every setting, password included, readable by its owner only.
# Quoted so that systemd's EnvironmentFile and a shell read the same value. FILE is replaced only by a complete one.
tracker_write_env_file() {
    local target="$1" name value
    local file="$target.tmp"
    (umask 077 && : >"$file") && chmod 600 "$file" || return 1
    for name in "${TRACKER_SETTINGS[@]}" AUTOBOT_REDIS_PASSWORD; do
        value="${!name:-}"
        [ -n "$value" ] || continue
        value="${value//\\/\\\\}"
        value="${value//\"/\\\"}"
        value="${value//\$/\\\$}"
        value="${value//\`/\\\`}"
        printf '%s="%s"\n' "$name" "$value" >>"$file" || return 1
    done
    mv "$file" "$target"
}

# tracker_env_json -- the members of an MCP client's "env" object. Never the password.
tracker_env_json() {
    local name value separator=""
    for name in "${TRACKER_SETTINGS[@]}"; do
        value="${!name:-}"
        [ -n "$value" ] || continue
        value="${value//\\/\\\\}"
        value="${value//\"/\\\"}"
        printf '%s"%s": "%s"' "$separator" "$name" "$value"
        separator=", "
    done
}
