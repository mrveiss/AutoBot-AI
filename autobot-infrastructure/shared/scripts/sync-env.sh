#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# sync-env.sh - Environment File Synchronization Script
# ======================================================
#
# Generates the frontend .env files from the master .env file. Only the managed
# block (between the "sync-env managed block" markers) is rewritten; every line
# outside it is preserved byte-for-byte and the file is replaced atomically.
# Maps AUTOBOT_* variables to VITE_* variables for Vite compatibility.
# Each VITE_* key lands only in the app that reads it (#18566): keys read by
# the main app alone go to autobot-frontend/.env, keys read by both apps go to
# both .env files. repo_tests/sync_env_targets_read_test.py guards the routing.
#
# Usage:
#   ./scripts/sync-env.sh           # Sync from master .env
#   ./scripts/sync-env.sh --check   # Check if sync is needed
#   ./scripts/sync-env.sh --force   # Force sync even if up to date
#
# Issue: #601 - SSOT Phase 1: Foundation
# Related: #599 - SSOT Configuration System Epic

set -uo pipefail
# Note: -e not used as count=$((count + 1)) returns 1 when count is 0

# =============================================================================
# Configuration
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"

MASTER_ENV="$PROJECT_ROOT/.env"
MAIN_DIR="$PROJECT_ROOT/autobot-frontend"
SLM_DIR="$PROJECT_ROOT/autobot-slm-frontend"
MAIN_ENV="$MAIN_DIR/.env"
SLM_ENV="$SLM_DIR/.env"
FRONTEND_DIRS=("$MAIN_DIR" "$SLM_DIR")
FRONTEND_ENVS=("$MAIN_ENV" "$SLM_ENV")

# VITE_* keys only the main app (autobot-frontend) reads; the SLM console never
# does. Every other mapped key is read by both apps. Keep in step with the
# mappings below -- the guard fails if a key is routed to an app that ignores it.
MAIN_ONLY_KEYS=(
    VITE_AI_STACK_PORT VITE_API_RETRY_ATTEMPTS VITE_API_RETRY_DELAY
    VITE_API_TIMEOUT VITE_BROWSER_PORT VITE_DEBUG VITE_DEPLOYMENT_MODE
    VITE_ENABLE_DEBUG VITE_NPU_WORKER_PORT VITE_WEBSOCKET_TIMEOUT
)
# VITE_* keys only the SLM console reads: the web client names no service host (#16258).
SLM_ONLY_KEYS=(
    VITE_AI_STACK_HOST VITE_FRONTEND_HOST VITE_NPU_WORKER_HOST VITE_REDIS_HOST
)

# Managed block: sync-env only ever writes between these markers, so hand-edited
# lines in a frontend .env survive a sync.
BLOCK_BEGIN="# >>> sync-env managed block"
BLOCK_END="# <<< sync-env managed block"
# First line of a file the pre-marker script wrote: the whole file was generated.
LEGACY_HEADER="# AUTO-GENERATED from master .env - DO NOT EDIT DIRECTLY"
LEGACY_BACKUP_SUFFIX=".pre-sync-env"
# Line inside the block recording the master .env content the block was generated from
FINGERPRINT_PREFIX="# Master-Fingerprint: "
MAIN_BLOCK=""
SLM_BLOCK=""
STAGED_MAIN=""
STAGED_SLM=""
WRITTEN_COUNT=0
# Mode given to a .env that did not exist before (mktemp would leave it 0600)
NEW_ENV_MODE=0644

# Sources an app "reads" a VITE_* key from: its src/ and vite.config.* plus the
# shared kit both apps import. Keep the suffixes in step with the guard.
KIT_SRC="$PROJECT_ROOT/libs/autobot-ui/src"
READ_INCLUDES=(
    --include='*.ts' --include='*.tsx' --include='*.js' --include='*.jsx'
    --include='*.vue' --include='*.mjs' --include='*.cjs' --include='*.mts'
)

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# =============================================================================
# Helper Functions
# =============================================================================

log_info() {
    echo -e "${BLUE}[INFO]${NC} $1"
}

log_success() {
    echo -e "${GREEN}[OK]${NC} $1"
}

log_warning() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1" >&2
}

# Check if master .env exists
check_master_env() {
    if [[ ! -f "$MASTER_ENV" ]]; then
        log_error "Master .env not found at: $MASTER_ENV"
        log_info "Please copy from .env.example and configure:"
        echo "  cp $PROJECT_ROOT/.env.example $MASTER_ENV"
        exit 1
    fi
}

# Check that both frontend directories exist
check_frontend_dir() {
    local dir
    for dir in "${FRONTEND_DIRS[@]}"; do
        if [[ ! -d "$dir" ]]; then
            log_error "Frontend directory not found at: $dir"
            exit 1
        fi
    done
}

# SHA-256 of the master .env content: what a managed block was generated from
master_fingerprint() {
    sha256sum -- "$MASTER_ENV" | cut -d' ' -f1
}

# The master fingerprint recorded inside the managed block of env file $1 (empty when absent)
block_fingerprint() {
    local begin end
    read -r begin end <<< "$(block_range "$1" 2> /dev/null)"
    [[ -n "$begin" ]] || return 0
    sed -n "${begin},${end}p" "$1" | tr -d '\r' | sed -n "s/^${FINGERPRINT_PREFIX}//p" | head -n1
}

# True when env file $1 is missing, has no block, or its block was generated from a different master
# .env than the current one. Content, not mtime: an unmanaged edit to the file must not look like a sync.
is_stale() {
    [[ ! -f "$1" ]] || ! has_block "$1" || [[ "$(block_fingerprint "$1")" != "$(master_fingerprint)" ]]
}

# True when $1 (a VITE_* key) is in MAIN_ONLY_KEYS
is_main_only() {
    local k
    for k in "${MAIN_ONLY_KEYS[@]}"; do
        [[ "$k" == "$1" ]] && return 0
    done
    return 1
}

# True when the app directory $1 reads key $2 in its src/, the shared kit or vite.config.*
app_reads() {
    grep -rqw "${READ_INCLUDES[@]}" -e "$2" "$1/src" "$KIT_SRC" 2> /dev/null \
        || grep -qw -e "$2" "$1"/vite.config.* 2> /dev/null
}

# True when $1 (a VITE_* key) is in SLM_ONLY_KEYS
is_slm_only() {
    local k
    for k in "${SLM_ONLY_KEYS[@]}"; do
        [[ "$k" == "$1" ]] && return 0
    done
    return 1
}

# Append one VITE_* line to the block of every app that reads the key.
# $1 = key, $2 = full KEY=value line, $3 = "mapped" (static routing) or
# "passthrough" (the key is read from the app sources).
# Returns 0 when the line was written to at least one app, 1 when no app reads
# it (an intentional skip), 2 when a write to a block file failed.
emit_line() {
    local key="$1" line="$2" mode="$3" wrote=1
    if [[ "$mode" == "mapped" ]]; then
        is_slm_only "$key" || echo "$line" >> "$MAIN_BLOCK" || return 2
        is_main_only "$key" || echo "$line" >> "$SLM_BLOCK" || return 2
        return 0
    fi
    if app_reads "$MAIN_DIR" "$key"; then
        echo "$line" >> "$MAIN_BLOCK" || return 2
        wrote=0
    fi
    if app_reads "$SLM_DIR" "$key"; then
        echo "$line" >> "$SLM_BLOCK" || return 2
        wrote=0
    fi
    [[ "$wrote" -eq 0 ]] || log_warning "Skipped $key: no app reads it"
    return "$wrote"
}

# Map one master-.env key/value to its VITE_* line on stdout (nothing if unmapped)
map_key() {
    local key="$1" value="$2"
    case "$key" in
        # Host mappings
        AUTOBOT_BACKEND_HOST)
            echo "VITE_BACKEND_HOST=$value"
            ;;
        AUTOBOT_FRONTEND_HOST)
            echo "VITE_FRONTEND_HOST=$value"
            ;;
        AUTOBOT_REDIS_HOST)
            echo "VITE_REDIS_HOST=$value"
            ;;
        AUTOBOT_AI_STACK_HOST)
            echo "VITE_AI_STACK_HOST=$value"
            ;;
        AUTOBOT_NPU_WORKER_HOST)
            echo "VITE_NPU_WORKER_HOST=$value"
            ;;
        AUTOBOT_BROWSER_SERVICE_HOST)
            echo "VITE_BROWSER_HOST=$value"
            ;;

        # Port mappings
        AUTOBOT_BACKEND_PORT)
            echo "VITE_BACKEND_PORT=$value"
            ;;
        AUTOBOT_FRONTEND_PORT)
            echo "VITE_FRONTEND_PORT=$value"
            ;;
        AUTOBOT_REDIS_PORT)
            echo "VITE_REDIS_PORT=$value"
            ;;
        AUTOBOT_OLLAMA_PORT)
            echo "VITE_OLLAMA_PORT=$value"
            ;;
        AUTOBOT_AI_STACK_PORT)
            echo "VITE_AI_STACK_PORT=$value"
            ;;
        AUTOBOT_NPU_WORKER_PORT)
            echo "VITE_NPU_WORKER_PORT=$value"
            ;;
        AUTOBOT_BROWSER_SERVICE_PORT)
            echo "VITE_BROWSER_PORT=$value"
            ;;
        AUTOBOT_VNC_PORT)
            echo "VITE_DESKTOP_VNC_PORT=$value"
            ;;
        AUTOBOT_VNC_CLIENT_PATH)
            echo "VITE_VNC_CLIENT_PATH=$value"
            ;;

        # Timeout mappings
        AUTOBOT_API_TIMEOUT)
            echo "VITE_API_TIMEOUT=$value"
            ;;
        AUTOBOT_API_RETRY_ATTEMPTS)
            echo "VITE_API_RETRY_ATTEMPTS=$value"
            ;;
        AUTOBOT_API_RETRY_DELAY)
            echo "VITE_API_RETRY_DELAY=$value"
            ;;
        AUTOBOT_WEBSOCKET_TIMEOUT)
            echo "VITE_WEBSOCKET_TIMEOUT=$value"
            ;;

        # Deployment settings
        AUTOBOT_DEPLOYMENT_MODE)
            echo "VITE_DEPLOYMENT_MODE=$value"
            ;;
        AUTOBOT_DEBUG)
            echo "VITE_DEBUG=$value"
            ;;
        AUTOBOT_DEBUG_MODE)
            echo "VITE_ENABLE_DEBUG=$value"
            ;;

        # Variables that already have VITE_ prefix - pass through
        VITE_*)
            echo "$key=$value"
            ;;
    esac
}

# Emit the managed block (markers, notice, generated lines from $1) on stdout;
# fails if any step fails so a partial block is never installed.
emit_block() {
    echo "$BLOCK_BEGIN" \
        && echo "# AUTO-GENERATED from master .env - DO NOT EDIT BETWEEN THE MARKERS" \
        && echo "# Run: ./scripts/sync-env.sh to regenerate from master .env" \
        && echo "# Lines outside this block are never touched." \
        && echo "# Issue: #601 - SSOT Configuration System" \
        && echo "# Generated: $(date '+%Y-%m-%d %H:%M:%S')" \
        && echo "${FINGERPRINT_PREFIX}$(master_fingerprint)" \
        && cat "$1" \
        && echo "$BLOCK_END"
}

# Line numbers (one per line) where marker $2 appears in file $1, tolerating CRLF
marker_lines() {
    sed 's/\r$//' "$1" | grep -nFx -e "$2" | cut -d: -f1
}

# Validate the managed block of env file $1. Prints "BEGIN END" line numbers
# when there is exactly one begin marker followed by exactly one end marker,
# prints nothing when there are neither, and returns 1 (logging the file) in
# any other state, so a malformed file is never rewritten.
block_range() {
    local -a begins ends
    mapfile -t begins < <(marker_lines "$1" "$BLOCK_BEGIN")
    mapfile -t ends < <(marker_lines "$1" "$BLOCK_END")
    if [[ ${#begins[@]} -eq 0 && ${#ends[@]} -eq 0 ]]; then
        return 0
    fi
    if [[ ${#begins[@]} -eq 1 && ${#ends[@]} -eq 1 && ${ends[0]} -gt ${begins[0]} ]]; then
        echo "${begins[0]} ${ends[0]}"
        return 0
    fi
    local counts="${#begins[@]} begin, ${#ends[@]} end markers, or wrong order"
    local hint="fix or remove the markers by hand. Nothing was written."
    log_error "Malformed sync-env managed block in $1 (${counts}); ${hint}"
    return 1
}

# Print target $1 then the new block from $2 (a newline is added only if the
# last user line lacks one).
append_block() {
    cat "$1" || return 1
    if [[ -s "$1" && -n "$(tail -c1 "$1")" ]]; then
        echo || return 1
    fi
    emit_block "$2"
}

# True when env file $1 has no managed block and starts with the header the
# pre-marker script wrote, i.e. it is a legacy generated file.
is_legacy_generated() {
    [[ -f "$1" && -z "$(block_range "$1" 2> /dev/null)" ]] \
        && [[ "$(head -n1 "$1" | tr -d '\r')" == "$LEGACY_HEADER" ]]
}

# Print legacy generated file $1 minus what the old script wrote: its leading
# comment/blank header and every VITE_* assignment. Other lines are kept.
strip_legacy() {
    awk 'h && (/^#/ || /^[[:space:]]*\r?$/) { next } { h = 0 }
        /^[[:space:]]*VITE_[A-Za-z0-9_]*=/ { next } { print }' h=1 "$1"
}

# Print legacy generated file $1 with its generated lines dropped, then the new
# block from $2. The caller has already saved a backup of $1.
migrate_legacy() {
    local rest rc
    rest="$(mktemp)" || return 1
    strip_legacy "$1" > "$rest" && append_block "$rest" "$2"
    rc=$?
    rm -f "$rest"
    return "$rc"
}

# Print the target file with the managed block replaced by the block in $2
# (appended when the file has none). Everything outside the markers is copied
# byte-for-byte. Returns non-zero when the state is malformed or any step fails.
splice_block() {
    local target="$1" blockfile="$2" range begin end
    if [[ ! -f "$target" ]]; then
        emit_block "$blockfile"
        return
    fi
    range="$(block_range "$target")" || return 1
    if [[ -z "$range" ]]; then
        is_legacy_generated "$target" && { migrate_legacy "$target" "$blockfile"; return; }
        append_block "$target" "$blockfile"
        return
    fi
    read -r begin end <<< "$range"
    head -n $((begin - 1)) "$target" \
        && emit_block "$blockfile" \
        && tail -n +$((end + 1)) "$target"
}

# Give temp file $2 the mode (must succeed) and owner/group (best effort, root
# only) of $1; a target that does not exist yet gets NEW_ENV_MODE.
copy_attrs() {
    if [[ ! -f "$1" ]]; then
        chmod "$NEW_ENV_MODE" "$2"
        return
    fi
    chmod --reference="$1" "$2" || return 1
    [[ "$(id -u)" -ne 0 ]] || chown --reference="$1" "$2" 2> /dev/null || true
}

# Phase 1: build the new content of env file $1 (managed block from $2) in a
# temp file next to the real file (symlinks are resolved so a symlinked .env
# stays a symlink). The temp path is stored in the global named $3 at once so
# cleanup can remove it. The env file itself is not touched.
stage_block() {
    local target blockfile="$2" tmp
    target="$(readlink -f -- "$1")" || return 1
    tmp="$(mktemp "$(dirname "$target")/.env.sync.XXXXXX")" || return 1
    printf -v "$3" '%s' "$tmp"
    if is_legacy_generated "$target"; then
        cp -p -- "$target" "$target$LEGACY_BACKUP_SUFFIX" || return 1
        log_warning "Migrating legacy generated $target (backup: $target$LEGACY_BACKUP_SUFFIX)"
    fi
    splice_block "$target" "$blockfile" > "$tmp" && copy_attrs "$target" "$tmp"
}

# Phase 2: atomically move staged temp file $2 over env file $1
install_staged() {
    local target
    target="$(readlink -f -- "$1")" || return 1
    mv -f "$2" "$target"
}

# Build both targets first, then move both: a failed build leaves neither touched.
# A failure at the move step can leave the first target updated; a rerun repairs
# it because the block replace is idempotent. STAGED_* needs no clearing after
# mv: cleanup then removes a nonexistent random temp path, never the live .env.
install_blocks() {
    if stage_block "$MAIN_ENV" "$MAIN_BLOCK" STAGED_MAIN \
        && stage_block "$SLM_ENV" "$SLM_BLOCK" STAGED_SLM \
        && install_staged "$MAIN_ENV" "$STAGED_MAIN" \
        && install_staged "$SLM_ENV" "$STAGED_SLM"; then
        return 0
    fi
    rm -f "$STAGED_MAIN" "$STAGED_SLM"
    return 1
}

# True when env file $1 contains a complete, well-formed managed block
has_block() {
    [[ -n "$(block_range "$1" 2> /dev/null)" ]]
}

# Remove temp files on exit; INT/TERM/HUP route through exit so this runs
cleanup() {
    rm -f "$MAIN_BLOCK" "$SLM_BLOCK"
    [[ -z "$STAGED_MAIN" ]] || rm -f "$STAGED_MAIN"
    [[ -z "$STAGED_SLM" ]] || rm -f "$STAGED_SLM"
}

# Fail before writing anything when any existing target has a malformed block
validate_targets() {
    local env
    for env in "${FRONTEND_ENVS[@]}"; do
        [[ ! -f "$env" ]] || block_range "$env" > /dev/null || return 1
    done
}

# =============================================================================
# Main Sync Function
# =============================================================================

# Read the master .env and write the mapped lines into the two block files;
# sets WRITTEN_COUNT to the number of variables written (no subshell, so
# warnings reach the terminal and the counter survives). Returns 1 when a block
# file could not be written, so a partial block is never installed.
generate_blocks() {
    local count=0 key value line mode
    while IFS= read -r line || [[ -n "$line" ]]; do
        # Skip empty lines and comments
        [[ -z "$line" ]] && continue
        [[ "$line" =~ ^[[:space:]]*# ]] && continue
        [[ "$line" =~ ^([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
        key="${BASH_REMATCH[1]}"
        value="${BASH_REMATCH[2]}"
        mode="mapped"
        [[ "$key" == VITE_* ]] && mode="passthrough"
        line="$(map_key "$key" "$value")"
        [[ -z "$line" ]] && continue
        emit_line "${line%%=*}" "$line" "$mode" && count=$((count + 1)) || [[ $? -eq 1 ]] || return 1
    done < "$MASTER_ENV"
    WRITTEN_COUNT="$count"
}

sync_env() {
    local force="${1:-false}"

    check_master_env
    check_frontend_dir

    # Skip when every target's block was generated from the current master .env (unless force mode)
    if [[ "$force" != "true" ]] && ! is_stale "$MAIN_ENV" && ! is_stale "$SLM_ENV"; then
        log_info "Frontend .env files are up to date (generated from the current master .env)"
        log_info "Use --force to regenerate anyway"
        return 0
    fi

    validate_targets || exit 1
    log_info "Generating frontend .env files from master .env..."
    trap cleanup EXIT
    trap 'exit 1' INT TERM HUP
    MAIN_BLOCK="$(mktemp)" || exit 1
    SLM_BLOCK="$(mktemp)" || exit 1

    generate_blocks || { log_error "Failed to write the generated blocks (temp space?); nothing installed"; exit 1; }
    install_blocks || { log_error "Failed to update $MAIN_ENV / $SLM_ENV"; exit 1; }

    log_success "Frontend .env files synchronized: $WRITTEN_COUNT variables written"
    log_info "Output: $MAIN_ENV"
    log_info "Output: $SLM_ENV"
}

# =============================================================================
# Check Function
# =============================================================================

check_sync() {
    check_master_env

    local env
    for env in "${FRONTEND_ENVS[@]}"; do
        if [[ ! -f "$env" ]]; then
            log_warning "Frontend .env does not exist: $env"
            log_info "Run: ./scripts/sync-env.sh to generate"
            exit 1
        fi
        local range
        range="$(block_range "$env")" || exit 1
        if [[ -z "$range" ]]; then
            log_warning "Frontend .env has no sync-env managed block: $env"
            log_info "Run: ./scripts/sync-env.sh to generate"
            exit 1
        fi
        if is_stale "$env"; then
            log_warning "Frontend .env is out of date: $env"
            log_info "Its managed block was not generated from the current master .env"
            log_info "Run: ./scripts/sync-env.sh to regenerate"
            exit 1
        fi
    done

    log_success "Frontend .env files are up to date"
}

# =============================================================================
# Main Entry Point
# =============================================================================

case "${1:-}" in
    --check)
        check_sync
        ;;
    --force)
        sync_env true
        ;;
    --help|-h)
        echo "Usage: $0 [--check|--force|--help]"
        echo ""
        echo "Options:"
        echo "  (none)   Sync if master .env changed since the last sync"
        echo "  --check  Check if sync is needed (exit 1 if needed)"
        echo "  --force  Force sync even if up to date"
        echo "  --help   Show this help message"
        echo ""
        echo "This script generates autobot-frontend/.env and autobot-slm-frontend/.env from the master"
        echo ".env file, mapping AUTOBOT_* variables to VITE_* for Vite compatibility,"
        echo "each key written only to the app that reads it."
        ;;
    *)
        sync_env false
        ;;
esac
