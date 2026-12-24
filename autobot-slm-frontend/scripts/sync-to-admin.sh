#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss

# SLM Admin Sync Script
# Syncs slm-admin to the management node (${AUTOBOT_SLM_HOST})

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PROJECT_ROOT="$SCRIPT_DIR"
while [ "$_PROJECT_ROOT" != "/" ] && [ ! -f "$_PROJECT_ROOT/.env" ]; do
    _PROJECT_ROOT="$(dirname "$_PROJECT_ROOT")"
done
source "$_PROJECT_ROOT/autobot-infrastructure/shared/scripts/lib/ssot-config.sh" || {
    echo "FATAL: $_PROJECT_ROOT/autobot-infrastructure/shared/scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
REMOTE_HOST="${AUTOBOT_SLM_HOST}"
REMOTE_USER="${AUTOBOT_SSH_USER:-autobot}"
# The deploy path ON THE REMOTE HOST, overridable without editing this script
# (#17329). Same shape as emergency-rollback.sh's REMOTE_BASE_DIR: a remote
# root must be nameable separately from any local one, and the default keeps
# today's behaviour exactly.
REMOTE_PATH="${AUTOBOT_SLM_ADMIN_REMOTE_PATH:-/home/autobot/slm-admin}"

echo "==================================="
echo "SLM Admin Deployment Sync"
echo "==================================="
echo "Source: $PROJECT_DIR"
echo "Target: $REMOTE_USER@$REMOTE_HOST:$REMOTE_PATH"
echo ""

# Check if remote is reachable
if ! ping -c 1 -W 2 "$REMOTE_HOST" > /dev/null 2>&1; then
    echo "ERROR: Cannot reach $REMOTE_HOST"
    exit 1
fi

# Sync source files (exclude node_modules and dist)
echo "Syncing source files..."
rsync -avz --chmod=o-w --delete \
    --exclude 'node_modules/' \
    --exclude 'dist/' \
    --exclude '.git/' \
    --exclude '*.log' \
    "$PROJECT_DIR/" \
    "$REMOTE_USER@$REMOTE_HOST:$REMOTE_PATH/"

echo ""
echo "Installing dependencies on remote..."
ssh "$REMOTE_USER@$REMOTE_HOST" "cd $REMOTE_PATH && npm install"

# Option to build
if [ "$1" = "--build" ]; then
    echo ""
    echo "Building for production..."
    ssh "$REMOTE_USER@$REMOTE_HOST" "cd $REMOTE_PATH && npm run build"
fi

# Option to start dev server
if [ "$1" = "--dev" ]; then
    echo ""
    echo "Starting development server..."
    ssh "$REMOTE_USER@$REMOTE_HOST" "cd $REMOTE_PATH && npm run dev"
fi

echo ""
echo "==================================="
echo "Sync complete!"
echo "==================================="
echo ""
echo "To start development server:"
echo "  ssh $REMOTE_USER@$REMOTE_HOST 'cd $REMOTE_PATH && npm run dev'"
echo ""
echo "To build for production:"
echo "  ssh $REMOTE_USER@$REMOTE_HOST 'cd $REMOTE_PATH && npm run build'"
echo ""
