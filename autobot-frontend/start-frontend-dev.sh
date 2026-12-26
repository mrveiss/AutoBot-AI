#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot Frontend Development Server Startup
# This script ensures the Vue.js development server starts properly with correct configuration

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../autobot-infrastructure/shared/scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../autobot-infrastructure/shared/scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

echo -e "${BLUE}🚀 AutoBot Frontend Development Server${NC}"
echo -e "${BLUE}======================================${NC}"

# Check if we're in the correct directory
if [ ! -f "package.json" ]; then
    echo -e "${RED}❌ Error: package.json not found. Run from autobot-user-frontend/.${NC}"
    exit 1
fi

# Check if node_modules exists
if [ ! -d "node_modules" ]; then
    echo -e "${YELLOW}📦 Installing dependencies...${NC}"
    npm install
fi

# Check for .env file
# Define centralized defaults (should match defaults.js)
DEFAULT_BACKEND_HOST="${AUTOBOT_BACKEND_HOST}"
DEFAULT_BACKEND_PORT="${AUTOBOT_BACKEND_PORT:-8001}"
DEFAULT_FRONTEND_PORT="${AUTOBOT_FRONTEND_PORT}"

if [ ! -f ".env" ]; then
    echo -e "${YELLOW}⚠️  Warning: .env file not found. Using centralized defaults.${NC}"
    echo -e "${YELLOW}   Backend will default to ${DEFAULT_BACKEND_HOST}:${DEFAULT_BACKEND_PORT}${NC}"
fi

# Load environment variables if .env exists
if [ -f ".env" ]; then
    export $(grep -v '^#' .env | xargs)
    echo -e "${GREEN}✅ Loaded environment variables from .env${NC}"
fi

# The .env above may leave the port blank; the port the library resolved then stands (#19316).
FRONTEND_PORT="${AUTOBOT_FRONTEND_PORT:-$DEFAULT_FRONTEND_PORT}"

# Show configuration
echo -e "${BLUE}📋 Configuration:${NC}"
echo -e "   Backend Host: ${VITE_BACKEND_HOST:-$DEFAULT_BACKEND_HOST}"
echo -e "   Backend Port: ${VITE_BACKEND_PORT:-$DEFAULT_BACKEND_PORT}"
echo -e "   Frontend Port: ${FRONTEND_PORT}"
echo -e "   Environment: ${VITE_ENV:-development}"

# Check if backend is accessible
echo -e "${BLUE}🔍 Checking backend connectivity...${NC}"
BACKEND_HOST=${VITE_BACKEND_HOST:-$DEFAULT_BACKEND_HOST}
BACKEND_PORT=${VITE_BACKEND_PORT:-$DEFAULT_BACKEND_PORT}

if curl -s --connect-timeout 5 "http://${BACKEND_HOST}:${BACKEND_PORT}/api/system/health" > /dev/null; then
    echo -e "${GREEN}✅ Backend is accessible at http://${BACKEND_HOST}:${BACKEND_PORT}${NC}"
else
    echo -e "${YELLOW}⚠️  Backend not accessible at http://${BACKEND_HOST}:${BACKEND_PORT}${NC}"
    echo -e "${YELLOW}   Frontend will still start but API calls may fail${NC}"
fi

# Kill any existing processes on port ${FRONTEND_PORT}
if lsof -ti:${FRONTEND_PORT} > /dev/null 2>&1; then
    echo -e "${YELLOW}🔄 Stopping existing processes on port ${FRONTEND_PORT}...${NC}"
    kill -9 $(lsof -ti:${FRONTEND_PORT}) 2>/dev/null || true
fi

echo -e "${GREEN}🚀 Starting Vue.js development server...${NC}"
echo -e "${GREEN}   Available at:${NC}"
echo -e "${GREEN}   - http://localhost:${FRONTEND_PORT}/${NC}"
echo -e "${GREEN}   - http://${DEFAULT_BACKEND_HOST}:${FRONTEND_PORT}/${NC}"
echo ""
echo -e "${BLUE}The desktop interface will be available at:${NC}"
echo -e "${BLUE}   http://${DEFAULT_BACKEND_HOST}:${FRONTEND_PORT}/desktop${NC}"
echo ""
echo -e "${YELLOW}Press Ctrl+C to stop the server${NC}"

# Start the development server
npm run dev -- --host 0.0.0.0 --port ${FRONTEND_PORT}
