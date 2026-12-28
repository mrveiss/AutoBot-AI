#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0

# AutoBot Environment Configuration - DeepSeek Setup
# This script configures AutoBot to use DeepSeek-R1 model

# Source centralized network configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/../network/network-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../network/network-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

echo "🔧 Configuring AutoBot for DeepSeek-R1 model..."

# LLM Configuration - Use AUTOBOT_DEFAULT_LLM_MODEL as primary
export AUTOBOT_DEFAULT_LLM_MODEL="deepseek-r1:14b"
export AUTOBOT_ORCHESTRATOR_LLM="deepseek-r1:14b"
export AUTOBOT_DEFAULT_LLM="ollama_deepseek-r1:14b"
export AUTOBOT_TASK_LLM="ollama_deepseek-r1:14b"

# Backend Configuration (use network-config defaults)
# #18810: the listen address and the address clients dial are separate settings
export AUTOBOT_BACKEND_BIND_HOST="${BACKEND_BIND_HOST:-0.0.0.0}"
export AUTOBOT_BACKEND_HOST="${BACKEND_HOST}"
export AUTOBOT_BACKEND_PORT="${BACKEND_PORT}"
export AUTOBOT_BACKEND_API_ENDPOINT="${BACKEND_URL}"
export AUTOBOT_OLLAMA_ENDPOINT="${AUTOBOT_OLLAMA_ENDPOINT:-http://localhost:11434/api/generate}"

# Frontend Configuration (use network-config defaults)
export VITE_API_BASE_URL="${BACKEND_URL}"

# Message Display - Show relevant debugging info
export AUTOBOT_SHOW_THOUGHTS="true"
export AUTOBOT_SHOW_PLANNING="true"
export AUTOBOT_SHOW_JSON="false"
export AUTOBOT_SHOW_DEBUG="false"
export AUTOBOT_SHOW_UTILITY="false"

# Chat Configuration
export AUTOBOT_CHAT_AUTO_SCROLL="true"
export AUTOBOT_CHAT_MAX_MESSAGES="100"

echo "✅ Environment configured for DeepSeek-R1!"
echo ""
echo "Current LLM settings:"
echo "  Model: $AUTOBOT_DEFAULT_LLM_MODEL"
echo "  Orchestrator: $AUTOBOT_ORCHESTRATOR_LLM"
echo "  Backend: $AUTOBOT_BACKEND_API_ENDPOINT"
echo "  Ollama: $AUTOBOT_OLLAMA_HOST"
echo ""
echo "To apply these settings, run:"
echo "  source scripts/set-env-deepseek.sh"
echo "  ./run_agent.sh"
