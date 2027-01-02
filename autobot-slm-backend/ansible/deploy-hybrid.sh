#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot Hybrid VM Deployment Script
# Deploys Docker containers to VMs while keeping backend on host
#

set -euo pipefail

# #13149: this defaulted to the deployed install, so running it from a checkout
# read or wrote the LIVE install instead of this tree. The shared helper resolves
# the root from this file's own location; AUTOBOT_PROJECT_ROOT still overrides.
# shellcheck source=scripts/lib/project_root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/lib/project_root.sh"

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../../autobot-infrastructure/shared/scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../../autobot-infrastructure/shared/scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
INVENTORY_FILE="$SCRIPT_DIR/inventory/production.yml"
PLAYBOOK_FILE="$SCRIPT_DIR/playbooks/deploy-hybrid-docker.yml"
# RedisInsight has no shared setting; the playbook takes its port from the inventory, so this does too (#23823).
REDIS_INSIGHT_PORT="$(sed -n 's/^ *redis_insight_port: *\([0-9]*\).*/\1/p' "$INVENTORY_FILE" 2>/dev/null || true)"
LOG_DIR="/tmp/autobot-deployment"
LOG_FILE="$LOG_DIR/hybrid-deployment-$(date +%Y%m%d-%H%M%S).log"

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Create log directory
mkdir -p "$LOG_DIR"

# Logging + preflight helpers (log, error_exit, success, check_prerequisites, test_connectivity)
# shellcheck source=scripts/lib/deploy-common.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../scripts/lib/deploy-common.sh"

# Show deployment plan
show_deployment_plan() {
    log "INFO" "🚀 AutoBot Hybrid Deployment Plan:"
    log "INFO" ""
    log "INFO" "VM1 (${AUTOBOT_FRONTEND_HOST}) - autobot-frontend:"
    log "INFO" "  • Vue.js Frontend (port ${AUTOBOT_FRONTEND_PORT})"
    log "INFO" "  • Nginx reverse proxy (port ${AUTOBOT_FRONTEND_HTTP_PORT}/${AUTOBOT_FRONTEND_TLS_PORT})"
    log "INFO" ""
    log "INFO" "VM2 (${AUTOBOT_NPU_WORKER_HOST}) - Backend (STAYS ON HOST):"
    log "INFO" "  • FastAPI backend running locally"
    log "INFO" "  • Will connect to services on VMs"
    log "INFO" ""
    log "INFO" "VM3 (${AUTOBOT_REDIS_HOST}) - autobot-database:"
    log "INFO" "  • Redis Stack (port ${AUTOBOT_REDIS_PORT})"
    log "INFO" "  • RedisInsight (port ${REDIS_INSIGHT_PORT})"
    log "INFO" ""
    log "INFO" "VM4 (${AUTOBOT_AI_STACK_HOST}) - autobot-aiml:"
    log "INFO" "  • AI Stack (port ${AUTOBOT_AI_STACK_PORT})"
    log "INFO" "  • NPU Worker (port ${AUTOBOT_NPU_WORKER_PORT})"
    log "INFO" "  • Ollama LLM server (port ${AUTOBOT_OLLAMA_PORT})"
    log "INFO" ""
    log "INFO" "VM5 (${AUTOBOT_BROWSER_SERVICE_HOST}) - autobot-browser:"
    log "INFO" "  • Playwright browser service (port ${AUTOBOT_BROWSER_SERVICE_PORT})"
    log "INFO" "  • VNC server for desktop access (port ${AUTOBOT_VNC_SERVER_PORT})"
    log "INFO" ""
}

# Deploy services to VMs
deploy_to_vms() {
    log "INFO" "🔄 Deploying Docker containers to VMs..."

    # The playbook publishes, opens and checks these ports; without them it uses the inventory's (#23823).
    local ports=(
        -e "backend_port=${AUTOBOT_BACKEND_PORT}"
        -e "frontend_port=${AUTOBOT_FRONTEND_PORT}"
        -e "nginx_http_port=${AUTOBOT_FRONTEND_HTTP_PORT}"
        -e "frontend_tls_port=${AUTOBOT_FRONTEND_TLS_PORT}"
        -e "redis_port=${AUTOBOT_REDIS_PORT}"
        -e "ai_stack_port=${AUTOBOT_AI_STACK_PORT}"
        -e "npu_worker_port=${AUTOBOT_NPU_WORKER_PORT}"
        -e "ollama_port=${AUTOBOT_OLLAMA_PORT}"
        -e "playwright_port=${AUTOBOT_BROWSER_SERVICE_PORT}"
        -e "vnc_rfb_port=${AUTOBOT_VNC_SERVER_PORT}"
    )

    # Run the hybrid deployment playbook
    if ansible-playbook -i "$INVENTORY_FILE" "$PLAYBOOK_FILE" "${ports[@]}" --ask-pass -v; then
        success "Deployment to VMs completed successfully"
    else
        error_exit "Deployment to VMs failed"
    fi
}

# Update local backend configuration
update_backend_config() {
    log "INFO" "🔧 Updating backend configuration for VM connections..."

    # Create environment file for backend with VM endpoints
    local env_file="${PROJECT_ROOT}/.env.hybrid"

    # #16686: the Redis credential is the SLM-generated one -- the file roles read through
    # _shared/tasks/read_redis_password.yml -- never a literal; its username goes with it (#16668).
    local slm_secrets=/etc/autobot/slm-secrets.env
    local redis_password="${AUTOBOT_REDIS_PASSWORD:-}" redis_username="${AUTOBOT_REDIS_USERNAME:-}"
    if [ -z "$redis_password" ] && [ -r "$slm_secrets" ]; then
        # `|| true`: under pipefail a missing key would abort the deploy (as read_redis_password.yml guards)
        redis_password=$(grep -oP '^AUTOBOT_REDIS_PASSWORD=\K.*' "$slm_secrets" | head -n1 || true)
        redis_username=${redis_username:-$(grep -oP '^AUTOBOT_REDIS_USERNAME=\K.*' "$slm_secrets" | head -n1 || true)}
    fi
    if [ -n "$redis_password" ]; then redis_username=${redis_username:-default}; fi

    cat > "$env_file" << EOF
# AutoBot Hybrid Configuration - Backend on Host, Services on VMs
# Generated: $(date)

# Backend Configuration (stays on host)
AUTOBOT_BACKEND_HOST=127.0.0.1
AUTOBOT_BACKEND_PORT=${AUTOBOT_BACKEND_PORT}

# VM Service Endpoints
AUTOBOT_REDIS_HOST=${AUTOBOT_REDIS_HOST}
AUTOBOT_REDIS_PORT=${AUTOBOT_REDIS_PORT}
AUTOBOT_REDIS_PASSWORD=${redis_password}
AUTOBOT_REDIS_USERNAME=${redis_username}

AUTOBOT_AI_STACK_HOST=${AUTOBOT_AI_STACK_HOST}
AUTOBOT_AI_STACK_PORT=${AUTOBOT_AI_STACK_PORT}

AUTOBOT_NPU_WORKER_HOST=${AUTOBOT_AI_STACK_HOST}
AUTOBOT_NPU_WORKER_PORT=${AUTOBOT_NPU_WORKER_PORT}

AUTOBOT_OLLAMA_HOST=${AUTOBOT_AI_STACK_HOST}
AUTOBOT_OLLAMA_PORT=${AUTOBOT_OLLAMA_PORT}

AUTOBOT_BROWSER_SERVICE_HOST=${AUTOBOT_BROWSER_SERVICE_HOST}
AUTOBOT_BROWSER_SERVICE_PORT=${AUTOBOT_BROWSER_SERVICE_PORT}

AUTOBOT_FRONTEND_HOST=${AUTOBOT_FRONTEND_HOST}
AUTOBOT_FRONTEND_PORT=${AUTOBOT_FRONTEND_PORT}
AUTOBOT_FRONTEND_SERVED_BY=vite

# No AUTOBOT_DEPLOYMENT_MODE: unset is auto-detect, which keeps the hosts above (#19316)

# Redis database numbers: redis-databases.yaml (#19232). Set AUTOBOT_REDIS_DB_<NAME> only
# where this deployment differs; a copy of the whole table here is a second source.
EOF

    success "Backend configuration updated: $env_file"
    log "INFO" "To use this config, run: export AUTOBOT_ENV_FILE=$env_file"
}

# Export the local Redis data, where there is a local Redis. This script imports nothing: the data-migration
# playbook does that (#24401). It returns 0 only when there is nothing to migrate.
migrate_data() {
    local found=""
    if command -v docker >/dev/null 2>&1; then
        if ! found=$(docker ps -a --filter "name=^autobot-redis$" --format '{{.Names}}'); then
            log "ERROR" "❌ Docker did not say whether there is a local Redis container"
            return 1
        fi
    fi
    if [[ -z "$found" ]]; then
        log "INFO" "No local autobot-redis container: there is nothing to migrate"
        return 0
    fi

    log "INFO" "💾 Exporting the data of the local Docker Redis..."

    local backup_dir dump auth
    backup_dir=$(mktemp -d) || return 1  # readable by its owner only
    dump="$backup_dir/redis-dump.rdb"
    auth="${REDIS_BACKUP_ENV_FILE:-/etc/autobot/redis-backup.env}"
    [[ -r "$auth" ]] || auth=/dev/null

    # The one way a dump is taken, run inside the container; the password file reaches it on stdin.
    if ! (umask 077 && docker exec -i autobot-redis \
        sh -c "$(cat "$SCRIPT_DIR/_shared/files/redis_dump.sh")" redis_dump \
        --env-file=/dev/stdin --timeout="${AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S:-}" --out=- <"$auth" >"$dump.partial") ||
        ! mv "$dump.partial" "$dump"; then
        rm -f "$dump.partial"
        log "ERROR" "❌ The local Redis data could not be exported, and nothing was imported"
        return 1
    fi

    log "ERROR" "❌ Redis data was NOT imported: the other host's Redis is unchanged. A copy is at $dump."
    log "ERROR" "playbooks/data-migration.yml migrates it: it makes its own export (not this file) and asks the other Redis first."
    return 1
}

# Validate deployment
validate_deployment() {
    log "INFO" "✅ Validating hybrid deployment..."

    # Test VM services
    local services=(
        "${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT}|Frontend"
        "${AUTOBOT_REDIS_HOST}:${AUTOBOT_REDIS_PORT}|Redis"
        "${AUTOBOT_REDIS_HOST}:${REDIS_INSIGHT_PORT}|RedisInsight"
        "${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT}|AI Stack"
        "${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_NPU_WORKER_PORT}|NPU Worker"
        "${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_OLLAMA_PORT}|Ollama"
        "${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT}|Browser Service"
    )

    local failed_services=()

    for service in "${services[@]}"; do
        local endpoint="${service%%|*}"
        local name="${service##*|}"
        local host="${endpoint%%:*}"
        local port="${endpoint##*:}"

        log "INFO" "Testing $name at $host:$port..."

        if nc -z -w5 "$host" "$port"; then
            success "$name is responding"
        else
            log "ERROR" "$name is not responding"
            failed_services+=("$name")
        fi
    done

    # Test backend connectivity to VM services
    log "INFO" "Testing backend connectivity to VM services..."

    # Test Redis connection
    if python3 -c "
import redis
import os
try:
    r = redis.Redis(host='${AUTOBOT_REDIS_HOST}', port=${AUTOBOT_REDIS_PORT}, password=os.environ.get('REDIS_PASSWORD', os.environ.get('AUTOBOT_REDIS_PASSWORD', '')), decode_responses=True)
    r.ping()
    print('✅ Backend can connect to VM Redis')
except Exception as e:
    print(f'❌ Backend cannot connect to VM Redis: {e}')
    exit(1)
"; then
        success "Backend → VM Redis connection verified"
    else
        failed_services+=("Backend → Redis connection")
    fi

    if [[ ${#failed_services[@]} -eq 0 ]]; then
        success "All services are running and accessible!"
    else
        log "ERROR" "Failed services: ${failed_services[*]}"
        return 1
    fi
}

# Show deployment summary
show_summary() {
    log "INFO" "🎉 AutoBot Hybrid Deployment Complete!"
    log "INFO" ""
    log "INFO" "Service Endpoints:"
    log "INFO" "  Frontend (VM):    http://${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT}"
    log "INFO" "  Backend (Host):   http://localhost:${AUTOBOT_BACKEND_PORT}"
    log "INFO" "  Redis (VM):       redis://${AUTOBOT_REDIS_HOST}:${AUTOBOT_REDIS_PORT}"
    log "INFO" "  RedisInsight:     http://${AUTOBOT_REDIS_HOST}:${REDIS_INSIGHT_PORT}"
    log "INFO" "  AI Stack (VM):    http://${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_AI_STACK_PORT}"
    log "INFO" "  NPU Worker (VM):  http://${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_NPU_WORKER_PORT}"
    log "INFO" "  Ollama (VM):      http://${AUTOBOT_AI_STACK_HOST}:${AUTOBOT_OLLAMA_PORT}"
    log "INFO" "  Browser (VM):     http://${AUTOBOT_BROWSER_SERVICE_HOST}:${AUTOBOT_BROWSER_SERVICE_PORT}"
    log "INFO" ""
    log "INFO" "Next Steps:"
    log "INFO" "  1. Update backend environment: export AUTOBOT_ENV_FILE=${PROJECT_ROOT}/.env.hybrid"
    log "INFO" "  2. Restart backend: python backend/main.py"
    log "INFO" "  3. Access frontend: http://${AUTOBOT_FRONTEND_HOST}:${AUTOBOT_FRONTEND_PORT}"
    log "INFO" ""
    log "INFO" "Log file: $LOG_FILE"
}

# Usage information
show_usage() {
    cat << EOF
AutoBot Hybrid VM Deployment Script

Usage: $0 [OPTIONS]

Options:
    --plan              Show deployment plan
    --deploy            Deploy services to VMs
    --migrate           Export the local Redis data, if there is any; imports nothing (see below)
    --validate          Validate deployment
    --full              Complete deployment (deploy + migrate + validate)
    --help              Show this help message

Redis data is imported by playbooks/data-migration.yml, never by this script: with a local autobot-redis
container, --migrate and --full end with an error after the export.

Examples:
    $0 --plan           # Show what will be deployed
    $0 --full           # Complete hybrid deployment
    $0 --validate       # Check if services are running

EOF
}

# Main execution
main() {
    local start_time=$(date +%s)

    log "INFO" "🤖 AutoBot Hybrid VM Deployment Starting..."
    log "INFO" "Timestamp: $(date)"
    log "INFO" "Log file: $LOG_FILE"

    if [[ $# -eq 0 ]]; then
        show_usage
        exit 1
    fi

    case $1 in
        --plan)
            check_prerequisites
            show_deployment_plan
            ;;
        --deploy)
            check_prerequisites
            test_connectivity
            deploy_to_vms
            update_backend_config
            ;;
        --migrate)
            check_prerequisites
            migrate_data
            ;;
        --validate)
            validate_deployment
            ;;
        --full)
            check_prerequisites
            test_connectivity
            show_deployment_plan
            log "INFO" "Press Enter to continue with deployment..."
            read
            deploy_to_vms
            update_backend_config
            local data_migrated=true
            migrate_data || data_migrated=false
            validate_deployment
            show_summary
            if [[ "$data_migrated" != true ]]; then
                error_exit "The deployment ran, but the Redis data was NOT migrated (see above)"
            fi
            ;;
        --help|-h)
            show_usage
            ;;
        *)
            log "ERROR" "Unknown option: $1"
            show_usage
            exit 1
            ;;
    esac

    local end_time=$(date +%s)
    local duration=$((end_time - start_time))
    log "INFO" "Deployment completed in ${duration} seconds"
}

# Run main function with all arguments
main "$@"
