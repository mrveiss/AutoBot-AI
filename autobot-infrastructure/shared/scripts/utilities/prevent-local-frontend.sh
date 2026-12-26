#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0

# prevent-local-frontend.sh
# Prevents accidental local frontend server startup
# Part of AutoBot Single Frontend Server Architecture enforcement

set -e

# #13149: this defaulted to the deployed install, so running it from a checkout
# read or wrote the LIVE install instead of this tree. The shared helper resolves
# the root from this file's own location; AUTOBOT_PROJECT_ROOT still overrides.
# shellcheck source=scripts/lib/project_root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../../../scripts/lib/project_root.sh"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
AUTOBOT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# Colors for output
RED='\033[0;31m'
YELLOW='\033[1;33m'
GREEN='\033[0;32m'
NC='\033[0m' # No Color

echo -e "${RED}⚠️  SINGLE FRONTEND SERVER ARCHITECTURE VIOLATION DETECTED${NC}"
echo ""
echo -e "${YELLOW}CRITICAL ERROR: Attempt to start local frontend server blocked${NC}"
echo ""
echo "AutoBot uses a SINGLE FRONTEND SERVER architecture:"
echo -e "  ✅ ${GREEN}ONLY ${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT} runs the frontend (Frontend VM)${NC}"
echo -e "  ❌ ${RED}NO frontend servers on main machine (${AUTOBOT_BACKEND_HOST})${NC}"
echo -e "  ❌ ${RED}NO local development servers (localhost:${AUTOBOT_FRONTEND_PORT})${NC}"
echo ""
echo "FORBIDDEN COMMANDS on main machine:"
echo "  • npm run dev"
echo "  • yarn dev"
echo "  • vite dev"
echo "  • Any command that starts a server on port ${AUTOBOT_FRONTEND_PORT}"
echo ""
echo "CORRECT DEVELOPMENT WORKFLOW:"
echo "1. Edit code locally in: ${PROJECT_ROOT}/autobot-slm-frontend/"
echo "2. Sync to Frontend VM: ./sync-frontend.sh"
echo "3. Frontend VM managed by: scripts/start-services.sh"
echo ""
echo -e "${RED}Running local frontend servers breaks the distributed architecture!${NC}"
echo ""
echo "Consequences of violation:"
echo "  • Port conflicts between local and VM servers"
echo "  • Configuration confusion (local vs VM environment variables)"
echo "  • API proxy routing failures"
echo "  • WebSocket connection issues"
echo "  • Lost development work due to sync conflicts"
echo ""
exit 1
