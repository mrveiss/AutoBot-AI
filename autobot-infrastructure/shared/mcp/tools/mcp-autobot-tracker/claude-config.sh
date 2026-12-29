#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Adds the tracker to an MCP client config (#19389). Source it after redis-env.sh.

# tracker_configure_claude FILE NODE SERVER_JS -- whatever it writes is readable by its owner only.
tracker_configure_claude() (
    umask 077
    local file="$1" entry
    entry="\"autobot-tracker\": {\"command\": \"$2\", \"args\": [\"$3\"], \"env\": {$(tracker_env_json)}}"
    if [[ ! -f "$file" ]]; then
        printf '{"mcpServers": {%s}}\n' "$entry" >"$file" && chmod 600 "$file"
    elif command -v jq >/dev/null 2>&1; then
        tracker_merge_claude "$file" "$entry"
    else
        echo "⚠️ jq not found, so $file is left as it is. Add this under \"mcpServers\" yourself:"
        echo "    $entry"
    fi
)

# tracker_merge_claude FILE ENTRY -- merge, so what the operator added (a password) stays. The tracker's own
# settings are replaced as a set: one that is no longer set does not live on in the file.
tracker_merge_claude() {
    local file="$1" spare
    # An older spare file may be readable by others: close it before anything is written into it.
    for spare in "$file.backup" "$file.tmp"; do
        : >>"$spare" && chmod 600 "$spare" || return 1
    done
    cp "$file" "$file.backup" &&
        jq --argjson new "{$2}" --arg names "${TRACKER_SETTINGS[*]}" '
            (.mcpServers // {}) as $old
            | ($old["autobot-tracker"].env // {}) as $env
            | ($env | delpaths([$names | split(" ")[] | [.]])) as $kept
            | .mcpServers = ($old * {"autobot-tracker": {env: null}} * {"autobot-tracker": {env: $kept}} * $new)
        ' "$file" >"$file.tmp" &&
        mv "$file.tmp" "$file" &&
        chmod 600 "$file"
}
