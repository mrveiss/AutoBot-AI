#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot Frontend Cache Clearing Script
# Clears the frontend's caches; --full also reinstalls the pinned packages. The build in dist/ is not a cache: nginx
# may be serving it, so it stays (#23868).

set -e

FULL=false
case "${1:-}" in
    "") ;;
    --full) FULL=true ;;
    *)
        echo "Usage: $0 [--full]" >&2
        exit 1
        ;;
esac

# Every path below is relative, so work in this script's own folder and not in the caller's (#23868).
cd "$(dirname "${BASH_SOURCE[0]}")"
if [ ! -f package-lock.json ]; then
    echo "FATAL: no package-lock.json beside this script -- nothing was cleared (#23868)" >&2
    exit 1
fi

STEP_FAILED=false

# Run a command, say how it went, and go on to the next step either way
run_step() {
    local description="$1"
    shift
    echo "📋 $description"
    if "$@"; then
        echo "✅ $description - SUCCESS"
    else
        echo "⚠️  $description - FAILED (continuing...)" >&2
        STEP_FAILED=true
    fi
    echo ""
}

echo "🧹 AutoBot Frontend Cache Clearing Started..."
echo "=========================================="

run_step "Clearing npm global cache" npm cache clean --force
run_step "Removing Vite caches" rm -rf node_modules/.vite .vite
run_step "Removing Node.js tool caches" rm -rf node_modules/.cache node_modules/.vitest
run_step "Removing ESLint caches" rm -rf node_modules/.eslintcache .eslintcache
run_step "Removing test and coverage reports" rm -rf playwright-report test-results coverage

# Installed packages are not a cache, and removing them breaks a running dev server, so only --full does it.
# npm ci removes node_modules itself and installs exactly what package-lock.json pins.
if [ "$FULL" = true ]; then
    echo "⚠️  A dev server running from this folder has to be restarted afterwards"
    run_step "Reinstalling packages from scratch" npm ci --no-audit
fi

echo "=========================================="
if [ "$STEP_FAILED" = true ]; then
    echo "❌ Frontend cache clearing finished, but a step failed, see above" >&2
    exit 1
fi
echo "✅ AutoBot Frontend Cache Clearing COMPLETED!"
echo ""
echo "🚀 Next steps:"
echo "   • The build in dist/ was kept. Run 'npm run build' to replace it"
echo "   • Run 'npm run dev' to start with clean cache"
echo "   • Hard refresh the browser (Ctrl+Shift+R), and clear its cache if API issues persist"
echo ""
echo "💡 Usage:"
echo "   bash clear-cache.sh          # Caches only"
echo "   bash clear-cache.sh --full   # Also reinstalls the packages (needs the network)"
