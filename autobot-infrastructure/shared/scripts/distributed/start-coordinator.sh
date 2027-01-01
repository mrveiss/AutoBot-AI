#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Start AutoBot Backend Coordinator for a Distributed, Role-Based Architecture
# This script runs on the main WSL machine (${AUTOBOT_BACKEND_HOST}) as the coordinator

set -e

# #13149: this defaulted to the deployed install, so running it from a checkout
# read or wrote the LIVE install instead of this tree. The shared helper resolves
# the root from this file's own location; AUTOBOT_PROJECT_ROOT still overrides.
# shellcheck source=scripts/lib/project_root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../../../scripts/lib/project_root.sh"

# Load SSOT configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
NC='\033[0m'

echo -e "${GREEN}🚀 Starting AutoBot Backend Coordinator${NC}"
echo -e "${BLUE}Coordinator Node: ${AUTOBOT_BACKEND_HOST}${NC}"
echo -e "${CYAN}Architecture: Distributed, Role-Based System${NC}"
echo ""

# Change to AutoBot directory
cd ${PROJECT_ROOT}

# Load environment variables for distributed mode
echo -e "${CYAN}📋 Loading distributed environment configuration...${NC}"
if [ -f ".env" ]; then
    echo "✅ Environment loaded from .env"  # by ssot-config.sh above; a second load would blank its hosts
else
    echo -e "${YELLOW}⚠️  .env file not found, using defaults${NC}"
fi

# Set distributed mode environment variables (SSOT provides defaults)
export AUTOBOT_DEPLOYMENT_MODE=distributed
export AUTOBOT_BACKEND_HOST="${AUTOBOT_BACKEND_HOST}"
# The other nodes dial AUTOBOT_BACKEND_HOST, so the backend listens there unless told otherwise.
export AUTOBOT_BACKEND_BIND_HOST="${AUTOBOT_BACKEND_BIND_HOST:-${AUTOBOT_BACKEND_HOST}}"
export AUTOBOT_REDIS_HOST="${AUTOBOT_REDIS_HOST}"
export AUTOBOT_FRONTEND_HOST="${AUTOBOT_FRONTEND_HOST}"
export AUTOBOT_AI_STACK_HOST="${AUTOBOT_AI_STACK_HOST}"
export AUTOBOT_NPU_WORKER_HOST="${AUTOBOT_NPU_WORKER_HOST}"
export AUTOBOT_BROWSER_SERVICE_HOST="${AUTOBOT_BROWSER_SERVICE_HOST}"

echo -e "${CYAN}🔧 Distributed Configuration:${NC}"
echo "  Backend Coordinator: ${AUTOBOT_BACKEND_HOST}:${AUTOBOT_BACKEND_PORT:-8001}"
echo "  Redis VM: ${AUTOBOT_REDIS_HOST}:${AUTOBOT_REDIS_PORT:-6379}"
echo "  Frontend VM: ${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT:-5173}"
echo "  NPU Worker VM: ${AUTOBOT_NPU_WORKER_HOST}:${AUTOBOT_NPU_WORKER_PORT:-8081}"
echo "  AI Stack VM: ${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT:-8080}"
echo "  Browser VM: ${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}"

# Test connectivity to remote VMs
echo ""
echo -e "${CYAN}📡 Testing distributed services connectivity...${NC}"

# Test Redis VM
if nc -z -w3 ${AUTOBOT_REDIS_HOST} ${AUTOBOT_REDIS_PORT:-6379}; then
    echo -e "  Redis VM: ${GREEN}✅ Connected${NC}"
else
    echo -e "  Redis VM: ${RED}❌ Failed${NC}"
    exit 1
fi

# Test other VMs
VMS_TO_TEST=(
    "Frontend:${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT:-5173}"
    "NPU Worker:${AUTOBOT_NPU_WORKER_HOST}:${AUTOBOT_NPU_WORKER_PORT:-8081}"
    "AI Stack:${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT:-8080}"
    "Browser:${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}"
)

for vm_test in "${VMS_TO_TEST[@]}"; do
    IFS=':' read -r name host port <<< "$vm_test"
    if nc -z -w3 "$host" "$port"; then
        echo -e "  $name VM: ${GREEN}✅ Connected${NC}"
    else
        echo -e "  $name VM: ${YELLOW}⚠️  Not accessible${NC}"
    fi
done

# Test the Ollama the backend dials (#18357); with no answer, nothing is probed or started
ollama_url="$(autobot_ollama_url)" || ollama_url=""
echo -n "  Ollama: "
if [ -z "$ollama_url" ]; then
    echo -e "${YELLOW}⚠️  Address unknown, not checked or started${NC}"
elif ! command -v curl >/dev/null 2>&1; then
    echo -e "${YELLOW}⚠️  Not checked (curl is missing)${NC}"
elif curl -gsf --noproxy localhost,127.0.0.1,::1 --max-time 3 "${ollama_url}/api/tags" >/dev/null 2>&1; then
    echo -e "${GREEN}✅ Connected${NC}"
else
    ollama_rc=$?
    ollama_address="${ollama_url#*://}"
    ollama_address="${ollama_address%%/*}"
    # This machine, by name or address; a host name that only begins with 127. is another one (#23916).
    local_ollama='^(localhost|127(\.[0-9]{1,3}){3}|\[::1\])(:[0-9]+)?$'
    # curl's 7 is "nothing listens there"; a server that rejects us (a certificate, say) is running.
    if [[ "$ollama_rc" == 7 && "$ollama_url" == http://* && "$ollama_address" =~ $local_ollama ]]; then
        echo -e "${YELLOW}⚠️  Not running${NC}"
        echo "    Starting Ollama in background..."
        # Told where to listen: its own default is another port than the one the backend may dial.
        OLLAMA_HOST="$ollama_address" nohup ollama serve > /tmp/ollama.log 2>&1 &
        sleep 3
    elif [[ "$ollama_rc" == 22 ]]; then
        echo -e "${YELLOW}⚠️  Server answered with an error${NC}"
    else
        echo -e "${YELLOW}⚠️  Server did not answer${NC}"
    fi
    echo "    Asked the address the environment and .env give; config.yaml is not read here."
fi

echo ""
echo -e "${CYAN}🧪 Testing distributed Redis connection...${NC}"
if python -c 'import sys; from autobot_shared.redis_client import test_redis_connection as ok; sys.exit(not ok())' > /tmp/redis_test.log 2>&1; then
    echo -e "${GREEN}✅ Distributed Redis connection successful${NC}"
else
    echo -e "${YELLOW}⚠️  Redis connection test failed${NC}"
    echo "Check /tmp/redis_test.log for details"
fi

echo ""
echo -e "${CYAN}🔥 Starting Backend Coordinator...${NC}"

# Kill any existing backend process
if pgrep -f "python.*autobot-backend/main.py" > /dev/null; then
    echo "Stopping existing backend process..."
    pkill -f "python.*autobot-backend/main.py"
    sleep 2
fi

# Set Python path
export PYTHONPATH="${PROJECT_ROOT}:$PYTHONPATH"

# Start backend with distributed configuration
echo "Starting FastAPI backend coordinator..."
mkdir -p "${PROJECT_ROOT}/logs"
cd "${PROJECT_ROOT}/autobot-backend"

# Start backend in background with logging. The full path is what the stop command above and below matches.
nohup python "${PROJECT_ROOT}/autobot-backend/main.py" > "${PROJECT_ROOT}/logs/backend-coordinator.log" 2>&1 &

BACKEND_PID=$!
echo "Backend coordinator started with PID: $BACKEND_PID"

# Wait for backend to start
echo "Waiting for backend to initialize..."
for i in {1..30}; do
    if curl -s "http://${AUTOBOT_BACKEND_HOST}:${AUTOBOT_BACKEND_PORT:-8001}/api/health" > /dev/null 2>&1; then
        echo -e "${GREEN}✅ Backend coordinator is running and healthy!${NC}"
        break
    fi

    if [ $i -eq 30 ]; then
        echo -e "${RED}❌ Backend failed to start within 30 seconds${NC}"
        echo "Check logs at: logs/backend-coordinator.log"
        exit 1
    fi

    echo -n "."
    sleep 1
done

echo ""
echo -e "${GREEN}🎉 AutoBot Distributed Architecture Started Successfully!${NC}"
echo ""
echo -e "${CYAN}📊 Access Points:${NC}"
echo "  Backend API: http://${AUTOBOT_BACKEND_HOST}:${AUTOBOT_BACKEND_PORT:-8001}"
echo "  Frontend: http://${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT:-5173}"
echo "  Redis Insight: http://${AUTOBOT_REDIS_HOST}:8002"
echo "  NPU Worker: http://${AUTOBOT_NPU_WORKER_HOST}:${AUTOBOT_NPU_WORKER_PORT:-8081}"
echo "  AI Stack: http://${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT:-8080}"
echo "  Browser Service: http://${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}"
echo "  Ollama: ${ollama_url:-address unknown}"
echo "  VNC Desktop: http://127.0.0.1:${AUTOBOT_VNC_PORT:-6080}"
echo ""
echo -e "${CYAN}📋 Management Commands:${NC}"
echo "  Health Check: bash ${SCRIPT_DIR}/check-health.sh"
echo "  View Logs: tail -f logs/backend-coordinator.log"
echo "  Stop Backend: pkill -f 'python.*autobot-backend/main.py'"
echo ""
echo -e "${BLUE}Backend coordinator is now running in distributed mode!${NC}"
