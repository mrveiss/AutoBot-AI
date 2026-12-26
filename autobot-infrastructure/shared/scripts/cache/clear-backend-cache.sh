#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot Backend Cache Clearing Script
# Comprehensive backend cache clearing for API configuration fixes

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/redis-caches.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/redis-caches.sh could not be sourced -- refusing to clear Redis without the list of cache databases (#23855)" >&2
    return 1 2>/dev/null || exit 1
}

# Every "find ." and relative "rm -rf" below works on the current folder, so it must be the project.
# Without a .env the project lookup can end at "/", which must never be cleaned.
if [ ! -d "${PROJECT_ROOT}/autobot-infrastructure" ]; then
    echo "FATAL: '${PROJECT_ROOT}' is not an AutoBot project folder -- nothing was cleared (#23855)" >&2
    exit 1
fi
cd "${PROJECT_ROOT}"

CLEAR_PIP=false
CLEAR_REDIS=false
REDIS_FAILED=false
CLEAR_LOGS=false
CLEAR_DOCKER=false
for option in "$@"; do
    case "$option" in
        --redis) CLEAR_REDIS=true ;;
        --logs) CLEAR_LOGS=true ;;
        --docker) CLEAR_DOCKER=true ;;
        --full) CLEAR_PIP=true; CLEAR_REDIS=true; CLEAR_LOGS=true; CLEAR_DOCKER=true ;;
        *) echo "Unknown option: $option" >&2; exit 1 ;;
    esac
done

echo "🧹 AutoBot Backend Cache Clearing Started..."
echo "============================================"

# Function to run command with error handling
run_command() {
    local cmd="$1"
    local description="$2"
    echo "📋 $description"
    if eval "$cmd"; then
        echo "✅ $description - SUCCESS"
    else
        echo "⚠️  $description - FAILED (continuing...)"
    fi
    echo ""
}

# Python cache clearing
echo "🐍 Clearing Python caches..."

# Clear __pycache__ directories
run_command "find . -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true" "Removing Python __pycache__ directories"

# Clear .pyc files
run_command "find . -name '*.pyc' -delete 2>/dev/null || true" "Removing Python .pyc files"

# Clear .pyo files
run_command "find . -name '*.pyo' -delete 2>/dev/null || true" "Removing Python .pyo files"

# Clear pytest cache
run_command "rm -rf .pytest_cache" "Removing pytest cache"

# Clear coverage cache
run_command "rm -rf .coverage htmlcov" "Removing coverage cache"

# Clear mypy cache
run_command "rm -rf .mypy_cache" "Removing mypy cache"

# Clear pip cache (if needed)
if [ "$CLEAR_PIP" = true ]; then
    run_command "python3 -m pip cache purge" "Purging pip cache"
fi

echo "🚀 FastAPI and application cache clearing..."

# Clear FastAPI route registration cache
run_command "rm -rf backend/__pycache__" "Removing backend cache"
run_command "rm -rf src/__pycache__" "Removing src cache"

# Clear Python module import cache if Python is running
echo "📝 Checking for running Python processes..."
PYTHON_PIDS=$(pgrep -f "python.*autobot" || true)
if [ ! -z "$PYTHON_PIDS" ]; then
    echo "⚠️  Found running Python processes: $PYTHON_PIDS"
    echo "💡 Consider stopping backend before cache clear for full effect"
else
    echo "✅ No running Python processes found"
fi

# Clear Redis cache if requested
if [ "$CLEAR_REDIS" = true ]; then
    echo "🗄️  Clearing Redis caches..."

    # Check if Redis is running
    if command -v redis-cli >/dev/null 2>&1; then
        clear_redis_caches || REDIS_FAILED=true
    else
        echo "⚠️  Redis CLI not available - skipping Redis cache clear"
        REDIS_FAILED=true
    fi
fi

# Clear log files if requested
if [ "$CLEAR_LOGS" = true ]; then
    echo "📄 Clearing log files..."
    run_command "find . -name '*.log' -type f -delete 2>/dev/null || true" "Removing log files"
    run_command "find . -name '*.log.*' -type f -delete 2>/dev/null || true" "Removing rotated log files"
fi

# Clear temporary files
echo "🗂️  Clearing temporary files..."
# Only entries not modified for a day: running jobs keep their secrets, inventories and output under these names.
run_command "find /tmp -maxdepth 1 \\( -name 'autobot_*' -o -name 'fastapi_*' \\) -mtime +0 -exec rm -rf {} +" "Removing old temp files"

# Clear uvicorn cache
run_command "rm -rf ~/.cache/uvicorn" "Removing uvicorn cache"

# Clear any virtual environment cache
if [ -d "venv" ]; then
    run_command "find venv -name '*.pyc' -delete 2>/dev/null || true" "Clearing venv cache files"
fi

if [ -d ".venv" ]; then
    run_command "find .venv -name '*.pyc' -delete 2>/dev/null || true" "Clearing .venv cache files"
fi

# Docker cache clearing if requested
if [ "$CLEAR_DOCKER" = true ]; then
    echo "🐳 Clearing Docker caches..."

    # Clear Docker build cache
    run_command "docker builder prune -f" "Clearing Docker build cache"

    # Clear unused Docker images
    run_command "docker image prune -f" "Removing unused Docker images"
fi

echo ""
echo "============================================"
echo "✅ AutoBot Backend Cache Clearing COMPLETED!"
echo ""
echo "📋 What was cleared:"
echo "   • Python bytecode and cache files"
echo "   • FastAPI and uvicorn caches"
echo "   • Application temporary files"

if [ "$CLEAR_REDIS" = true ] && [ "$REDIS_FAILED" = false ]; then
    echo "   • Redis cache databases"
fi

if [ "$CLEAR_LOGS" = true ]; then
    echo "   • Application log files"
fi

if [ "$CLEAR_DOCKER" = true ]; then
    echo "   • Docker build and image caches"
fi

echo ""
echo "🚀 Next steps:"
echo "   • Restart backend service for full effect"
echo "   • Check API endpoints for configuration loading"
echo "   • Monitor logs for any cache-related issues"
echo ""
echo "💡 Usage:"
echo "   ./clear-backend-cache.sh          # Basic cache clear"
echo "   ./clear-backend-cache.sh --redis  # Include Redis cache"
echo "   ./clear-backend-cache.sh --logs   # Include log files"
echo "   ./clear-backend-cache.sh --docker # Include Docker cache"
echo "   ./clear-backend-cache.sh --full   # Clear everything"
echo ""

if [ "$REDIS_FAILED" = true ]; then
    echo "❌ The Redis caches were not all cleared, see above" >&2
    exit 1
fi
