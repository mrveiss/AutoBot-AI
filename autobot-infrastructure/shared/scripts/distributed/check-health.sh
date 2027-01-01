#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Check health of all distributed AutoBot services


# #13149: this defaulted to the deployed install, so running it from a checkout
# read or wrote the LIVE install instead of this tree. The shared helper resolves
# the root from this file's own location; AUTOBOT_PROJECT_ROOT still overrides.
# shellcheck source=scripts/lib/project_root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../../../scripts/lib/project_root.sh"
# =============================================================================
# SSOT Configuration - Issue #694
# =============================================================================
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# #14172: the first path is an expected miss (callers sit at two different
# depths), so only its stderr is discarded. The LAST attempt keeps its stderr
# and a failure is fatal -- the old fallback re-read .env and carried on with
# every ${VAR:-literal} silently taking its hardcoded right-hand side.
# shellcheck source=/dev/null
source "$SCRIPT_DIR/../lib/ssot-config.sh" 2>/dev/null || source "$SCRIPT_DIR/lib/ssot-config.sh" || {
    echo "FATAL: ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

echo "AutoBot Distributed Services Health Check"
echo "============================================="

# Service configuration using SSOT variables
declare -A SERVICES=(
    ["Backend (Local)"]="${AUTOBOT_BACKEND_HOST}:${AUTOBOT_BACKEND_PORT:-8001}/api/health"
    ["Redis VM"]="${AUTOBOT_REDIS_HOST}:${AUTOBOT_REDIS_PORT:-6379}"
    ["NPU Worker VM"]="${AUTOBOT_NPU_WORKER_HOST}:${AUTOBOT_NPU_WORKER_PORT:-8081}/health"
    ["Frontend VM"]="${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT:-5173}"
    ["AI Stack VM"]="${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT:-8080}/health"
    ["Browser VM"]="${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}/health"
)

for service_name in "${!SERVICES[@]}"; do
    endpoint="${SERVICES[$service_name]}"
    echo -n "Checking $service_name... "

    if [[ $endpoint == *":"*"/api/"* ]] || [[ $endpoint == *":"*"/health"* ]]; then
        # HTTP endpoint
        if curl -s --max-time 5 "http://$endpoint" >/dev/null 2>&1; then
            echo "OK"
        else
            echo "Failed"
        fi
    else
        # TCP port check
        IFS=':' read -r host port <<< "$endpoint"
        if nc -z -w3 "$host" "$port" 2>/dev/null; then
            echo "OK"
        else
            echo "Failed"
        fi
    fi
done

# Ollama is checked on the URL itself: it can be https or carry a path (#18357).
ollama_url="$(autobot_ollama_url)" || ollama_url=""
echo -n "Checking Ollama... "
if [ -z "$ollama_url" ]; then
    echo "Unknown (address could not be determined)"
elif curl -gsf --max-time 5 "${ollama_url}/api/tags" >/dev/null 2>&1; then
    echo "OK"
else
    echo "Failed"
fi

echo ""
echo "Service URLs:"
echo "  Backend API: http://${AUTOBOT_BACKEND_HOST}:${AUTOBOT_BACKEND_PORT:-8001}"
echo "  Frontend: http://${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT:-5173}"
echo "  Redis Insight: http://${AUTOBOT_REDIS_HOST}:8002"
echo "  AI Stack: http://${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT:-8080}"
echo "  NPU Worker: http://${AUTOBOT_NPU_WORKER_HOST}:${AUTOBOT_NPU_WORKER_PORT:-8081}"
echo "  Browser Service: http://${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}"
echo "  Ollama: ${ollama_url:-address unknown}"
echo "  VNC Desktop: http://${AUTOBOT_BACKEND_HOST}:${AUTOBOT_VNC_PORT:-6080}"

echo ""
echo "Distributed Architecture Status:"
echo "  Main WSL (${AUTOBOT_BACKEND_HOST}): Backend API + Ollama + VNC"
echo "  Frontend VM (${AUTOBOT_FRONTEND_HOST}): Vue.js Web Interface"
echo "  NPU Worker VM (${AUTOBOT_NPU_WORKER_HOST}): Intel OpenVINO + Hardware Acceleration"
echo "  Redis VM (${AUTOBOT_REDIS_HOST}): Redis Stack + Vector Storage"
echo "  AI Stack VM (${AUTOBOT_AI_STACK_HOST}): AI Processing Services"
echo "  Browser VM (${AUTOBOT_BROWSER_SERVICE_HOST}): Playwright Automation"

echo ""
echo "Testing Distributed Redis Connection:"
cd "${PROJECT_ROOT}"
if python -c 'import sys; from autobot_shared.redis_client import test_redis_connection as ok; sys.exit(not ok())' >/dev/null 2>&1; then
    echo "  Redis Connection: OK"
else
    echo "  Redis Connection: Failed"
fi
