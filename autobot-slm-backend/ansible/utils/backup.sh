#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot Backup Utility
# Comprehensive backup solution for the AutoBot deployment (hypervisor-agnostic)
#

set -euo pipefail

# Configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../../../autobot-infrastructure/shared/scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../../../autobot-infrastructure/shared/scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
ANSIBLE_DIR="$(dirname "$SCRIPT_DIR")"
INVENTORY_FILE="$ANSIBLE_DIR/inventory/production.yml"
# The install root's one definition, autobot.base_dir (#18587, #18882); backups live under it.
# A host or extra-vars override is not visible from this file: pass the deployed root as
# AUTOBOT_BASE_DIR (the variable autobot_shared.paths and ssot-config.sh already honour).
_INSTALL_ROOT="${AUTOBOT_BASE_DIR:-$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["autobot"]["base_dir"])' "$ANSIBLE_DIR/inventory/group_vars/all.yml")}"
BACKUP_BASE_DIR="$_INSTALL_ROOT/backups"
LOG_DIR="/var/log/autobot/backup"
LOG_FILE="$LOG_DIR/backup-$(date +%Y%m%d-%H%M%S).log"

# VM endpoints (from SSOT config)
DATABASE_HOST="${AUTOBOT_REDIS_HOST}"
BACKEND_HOST="${AUTOBOT_BACKEND_HOST}"
AIML_HOST="${AUTOBOT_AI_STACK_HOST}"
FRONTEND_HOST="${AUTOBOT_FRONTEND_HOST}"
BROWSER_HOST="${AUTOBOT_BROWSER_SERVICE_HOST}"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

# Logging function
log() {
    local level="$1"
    shift
    local message="$*"
    local timestamp=$(date '+%Y-%m-%d %H:%M:%S')

    mkdir -p "$LOG_DIR"

    case "$level" in
        "INFO")  echo -e "${GREEN}[INFO]${NC}  $message" | tee -a "$LOG_FILE" ;;
        "WARN")  echo -e "${YELLOW}[WARN]${NC}  $message" | tee -a "$LOG_FILE" ;;
        "ERROR") echo -e "${RED}[ERROR]${NC} $message" | tee -a "$LOG_FILE" ;;
        "DEBUG") echo -e "${BLUE}[DEBUG]${NC} $message" | tee -a "$LOG_FILE" ;;
        *)       echo "[$level] $message" | tee -a "$LOG_FILE" ;;
    esac
}

source "$SCRIPT_DIR/backup-backend-data.sh"

# Create backup directory with timestamp
create_backup_dir() {
    local backup_type="$1"
    local timestamp=$(date +%Y%m%d-%H%M%S)
    local backup_dir="$BACKUP_BASE_DIR/$backup_type-$timestamp"

    # A backup holds the data of users: only its owner may look inside (#24204).
    # A second run in the same second fails here instead of writing into the first one's files.
    mkdir -p "$BACKUP_BASE_DIR" && mkdir -m 700 "$backup_dir" || return 1
    echo "$backup_dir"
}

# The one way a Redis dump is taken, shared with the playbooks (#24401).
REDIS_DUMP_SCRIPT="$ANSIBLE_DIR/_shared/files/redis_dump.sh"

# Run the shared script on the Redis host. The arguments reach a remote shell: fixed words and numbers only,
# never a credential. The script reads that on the host.
redis_on_node() {
    ssh "autobot@$DATABASE_HOST" "sh -s -- --port=${AUTOBOT_REDIS_PORT} $*" < "$REDIS_DUMP_SCRIPT"
}

# Copy the append-only data if it exists, from where Redis says its data is.
#
# Redis 7 keeps it in a DIRECTORY -- `appenddirname` defaults to `appendonlydir`
# -- holding the manifest plus the base and incr files; Redis 6 and earlier keep
# a single `appendonly.aof` at the data root. Asking only for the pre-7 file
# matched nothing on a Redis 7 host and the `2>/dev/null` turned that into a
# warning nobody reads. Same defect as the nightly template's (#17932).
backup_redis_aof() {
    local backup_dir="$1"
    local dir
    dir=$(redis_on_node "CONFIG GET dir" | sed -n '2p' | tr -d '\r') || dir=""
    if [[ "$dir" != /* ]]; then
        log "WARN" "⚠️ Redis did not say where its data is; no AOF copied"
    elif (umask 077 && scp -r "autobot@$DATABASE_HOST:$dir/appendonlydir" \
        "$backup_dir/redis-appendonlydir" 2>/dev/null); then
        log "INFO" "✅ Redis AOF backup completed (appendonlydir)"
    elif (umask 077 && scp "autobot@$DATABASE_HOST:$dir/appendonly.aof" \
        "$backup_dir/redis-appendonly.aof" 2>/dev/null); then
        log "INFO" "✅ Redis AOF backup completed (appendonly.aof)"
    else
        log "WARN" "⚠️ Redis AOF data not found or not accessible"
    fi
}

# Backup Redis database. One snapshot holds all the databases.
backup_redis() {
    local backup_dir="$1"
    local dump="$backup_dir/redis-dump.rdb"

    log "INFO" "🗄️ Backing up Redis database..."

    # The name redis-dump.rdb appears only once the whole snapshot arrived; why it did not is on stderr.
    if ! (umask 077 && redis_on_node "--out=- --timeout=${AUTOBOT_SLM_REDIS_SAVE_TIMEOUT_S:-}" >"$dump.partial" 2> >(tee -a "$LOG_FILE" >&2)) ||
        ! mv "$dump.partial" "$dump"; then
        rm -f "$dump.partial"
        log "ERROR" "❌ Failed to create Redis backup"
        return 1
    fi
    log "INFO" "✅ Redis RDB backup completed"

    backup_redis_aof "$backup_dir"
    (umask 077 && redis_on_node "info" >"$backup_dir/redis-info.txt") || log "WARN" "⚠️ Redis info not saved"
}

# Backup model files
backup_models() {
    local backup_dir="$1"

    log "INFO" "🤖 Backing up AI/ML models..."

    local model_backup_dir="$backup_dir/models"
    mkdir -p "$model_backup_dir"

    # Sync model files from AI/ML VM
    if rsync -av --compress "autobot@$AIML_HOST:/var/lib/autobot/models/" "$model_backup_dir/"; then
        log "INFO" "✅ Model files backup completed"

        # Create model inventory
        find "$model_backup_dir" -type f -exec ls -lh {} \; > "$backup_dir/model-inventory.txt"

        return 0
    else
        log "ERROR" "❌ Failed to backup model files"
        return 1
    fi
}

# Backup configuration files
backup_configs() {
    local backup_dir="$1"

    log "INFO" "⚙️ Backing up configuration files..."

    local config_backup_dir="$backup_dir/config"
    mkdir -p "$config_backup_dir"

    # Backup from each VM
    for vm_host in "$FRONTEND_HOST:frontend" "$BACKEND_HOST:backend" "$DATABASE_HOST:database" "$AIML_HOST:aiml" "$BROWSER_HOST:browser"; do
        IFS=':' read -r host vm_name <<< "$vm_host"

        local vm_config_dir="$config_backup_dir/$vm_name"
        mkdir -p "$vm_config_dir"

        # Backup system configuration
        rsync -av --compress "autobot@$host:/etc/autobot/" "$vm_config_dir/etc-autobot/" 2>/dev/null || true

        # Backup service configurations
        case "$vm_name" in
            "frontend")
                rsync -av --compress "autobot@$host:/etc/nginx/sites-available/" "$vm_config_dir/nginx/" 2>/dev/null || true
                ;;
            "backend")
                rsync -av --compress "autobot@$host:/etc/systemd/system/autobot-*" "$vm_config_dir/systemd/" 2>/dev/null || true
                ;;
            "database")
                rsync -av --compress "autobot@$host:/etc/redis-stack/" "$vm_config_dir/redis/" 2>/dev/null || true
                ;;
            "aiml")
                rsync -av --compress "autobot@$host:/opt/intel/openvino/" "$vm_config_dir/openvino/" 2>/dev/null || true
                ;;
            "browser")
                rsync -av --compress "autobot@$host:/home/autobot/.vnc/" "$vm_config_dir/vnc/" 2>/dev/null || true
                ;;
        esac
    done

    log "INFO" "✅ Configuration backup completed"
    return 0
}

# Backup application data
backup_app_data() {
    local backup_dir="$1"

    log "INFO" "📁 Backing up application data..."

    local data_backup_dir="$backup_dir/data"
    mkdir -p "$data_backup_dir"
    local failed=0

    backup_backend_data "$data_backup_dir" || failed=1

    # Backup logs from all VMs
    local logs_backup_dir="$data_backup_dir/logs"
    mkdir -p "$logs_backup_dir"

    for vm_host in "$FRONTEND_HOST:frontend" "$BACKEND_HOST:backend" "$DATABASE_HOST:database" "$AIML_HOST:aiml" "$BROWSER_HOST:browser"; do
        IFS=':' read -r host vm_name <<< "$vm_host"

        rsync -av --compress --exclude="*.tmp" "autobot@$host:/var/log/autobot/" "$logs_backup_dir/$vm_name/" 2>/dev/null || true
    done

    if [[ "$failed" -eq 0 ]]; then
        log "INFO" "✅ Application data backup completed"
    else
        log "ERROR" "❌ Application data backup is incomplete"
    fi
    return "$failed"
}

# Create system inventory
create_inventory() {
    local backup_dir="$1"

    log "INFO" "📋 Creating system inventory..."

    local inventory_file="$backup_dir/system-inventory.txt"

    cat > "$inventory_file" << EOF
AutoBot System Inventory
========================
Backup Date: $(date)
Backup Directory: $backup_dir

VM Configuration:
EOF

    for vm_host in "$FRONTEND_HOST:Frontend" "$BACKEND_HOST:Backend" "$DATABASE_HOST:Database" "$AIML_HOST:AI/ML" "$BROWSER_HOST:Browser"; do
        IFS=':' read -r host vm_name <<< "$vm_host"

        echo "" >> "$inventory_file"
        echo "$vm_name VM ($host):" >> "$inventory_file"
        echo "=========================" >> "$inventory_file"

        # Get system info
        ssh "autobot@$host" "uname -a" >> "$inventory_file" 2>/dev/null || echo "  System info: Not available" >> "$inventory_file"
        ssh "autobot@$host" "df -h" >> "$inventory_file" 2>/dev/null || echo "  Disk info: Not available" >> "$inventory_file"
        ssh "autobot@$host" "free -h" >> "$inventory_file" 2>/dev/null || echo "  Memory info: Not available" >> "$inventory_file"
        ssh "autobot@$host" "systemctl list-units --type=service --state=active | grep autobot" >> "$inventory_file" 2>/dev/null || echo "  AutoBot services: Not available" >> "$inventory_file"
    done

    log "INFO" "✅ System inventory created"
    return 0
}

# Full backup
full_backup() {
    log "INFO" "🚀 Starting full AutoBot backup..."

    local backup_dir
    backup_dir=$(create_backup_dir "full")

    local start_time=$(date +%s)
    local success=0
    local app_data="Yes"

    # Perform all backup types
    backup_redis "$backup_dir" || success=$((success + 1))
    backup_models "$backup_dir" || success=$((success + 1))
    backup_configs "$backup_dir" || success=$((success + 1))
    backup_app_data "$backup_dir" || { success=$((success + 1)); app_data="Incomplete, see $LOG_FILE"; }
    create_inventory "$backup_dir" || success=$((success + 1))

    # Create backup manifest
    cat > "$backup_dir/backup-manifest.txt" << EOF
AutoBot Full Backup Manifest
============================
Backup Date: $(date)
Backup Directory: $backup_dir
Backup Duration: $(( $(date +%s) - start_time )) seconds

Components Backed Up:
- Redis Database: $([ -f "$backup_dir/redis-dump.rdb" ] && echo "Yes" || echo "No")
- AI/ML Models: $([ -d "$backup_dir/models" ] && echo "Yes" || echo "No")
- Configuration: $([ -d "$backup_dir/config" ] && echo "Yes" || echo "No")
- Application Data: $app_data
- System Inventory: $([ -f "$backup_dir/system-inventory.txt" ] && echo "Yes" || echo "No")

Backup Size: $(du -sh "$backup_dir" | cut -f1)

Restoration Command:
./restore.sh --from-backup="$backup_dir"
EOF

    # Compress backup if requested
    if [[ "${COMPRESS_BACKUP:-false}" == "true" ]]; then
        log "INFO" "🗜️ Compressing backup..."
        # The archive holds the data of users: only its owner may read it (#24204).
        (umask 077 && tar -czf "$backup_dir.tar.gz" -C "$(dirname "$backup_dir")" "$(basename "$backup_dir")")
        rm -rf "$backup_dir"
        backup_dir="$backup_dir.tar.gz"
    fi

    local end_time=$(date +%s)
    local duration=$((end_time - start_time))

    if [[ $success -eq 0 ]]; then
        log "INFO" "🎉 Full backup completed successfully in ${duration} seconds"
        log "INFO" "📁 Backup location: $backup_dir"
    else
        log "WARN" "⚠️ Backup completed with $success warnings/errors in ${duration} seconds"
        log "INFO" "📁 Backup location: $backup_dir"
    fi

    return $success
}

# Quick backup (Redis only)
quick_backup() {
    log "INFO" "⚡ Starting quick backup (Redis only)..."

    local backup_dir
    backup_dir=$(create_backup_dir "quick")

    backup_redis "$backup_dir"

    log "INFO" "✅ Quick backup completed"
    log "INFO" "📁 Backup location: $backup_dir"
}

# Cleanup old backups
cleanup_backups() {
    local retention_days="${1:-30}"

    log "INFO" "🧹 Cleaning up backups older than $retention_days days..."

    # Only the backups themselves: inside them are folders and archives of users with their own, older dates (#24204).
    find "$BACKUP_BASE_DIR" -mindepth 1 -maxdepth 1 -name "*-20*" -type d -mtime "+$retention_days" -exec rm -rf {} \; 2>/dev/null || true
    find "$BACKUP_BASE_DIR" -mindepth 1 -maxdepth 1 -name "*.tar.gz" -mtime "+$retention_days" -exec rm -f {} \; 2>/dev/null || true

    log "INFO" "✅ Backup cleanup completed"
}

# List available backups
list_backups() {
    log "INFO" "📋 Available AutoBot backups:"

    if [[ -d "$BACKUP_BASE_DIR" ]]; then
        find "$BACKUP_BASE_DIR" -maxdepth 1 -name "*-20*" -type d -o -name "*.tar.gz" | sort -r | while read -r backup; do
            local backup_name=$(basename "$backup")
            local backup_size=$(du -sh "$backup" 2>/dev/null | cut -f1 || echo "Unknown")
            local backup_date=$(stat -c %y "$backup" 2>/dev/null | cut -d' ' -f1 || echo "Unknown")

            echo "  📦 $backup_name ($backup_size) - $backup_date"
        done
    else
        log "INFO" "No backups found at $BACKUP_BASE_DIR"
    fi
}

# Usage information
show_usage() {
    cat << EOF
AutoBot Backup Utility

USAGE:
  $0 [OPTIONS]

OPTIONS:
  --full              Complete backup (Redis, models, configs, data)
  --quick             Quick backup (Redis database only)
  --redis             Backup Redis database only
  --models            Backup AI/ML models only
  --configs           Backup configuration files only
  --data              Backup application data only
  --compress          Compress backup (works with --full)
  --cleanup [days]    Clean up backups older than N days (default: 30)
  --list              List available backups
  --help              Show this help

EXAMPLES:
  $0 --full                    # Full backup
  $0 --full --compress         # Full backup with compression
  $0 --quick                   # Quick Redis backup
  $0 --cleanup 7               # Remove backups older than 7 days
  $0 --list                    # List available backups

BACKUP LOCATIONS:
  Base Directory: $BACKUP_BASE_DIR
  Log File: $LOG_FILE

ENVIRONMENT:
  AUTOBOT_BASE_DIR    Deployed install root when it differs from inventory/group_vars/all.yml

BACKEND DATA:
  The data folder is read from the backend's .env file; data/ beside the
  backend's code (chats and some databases) is copied too. The keys in them
  (service-keys/ and secrets.key) are never copied: keep secrets.key somewhere
  else, without it the stored secrets in the backup cannot be read.

PREREQUISITES:
  - SSH key authentication to all VMs
  - Sufficient disk space for backups
  - Network connectivity to all VMs

EOF
}

# Main execution
main() {
    if [[ $# -eq 0 ]]; then
        show_usage
        exit 1
    fi

    # Read first: the backup starts as soon as its own option is reached, and --compress is written after it.
    local argument
    for argument in "$@"; do
        [[ "$argument" != "--compress" ]] || export COMPRESS_BACKUP=true
    done

    while [[ $# -gt 0 ]]; do
        case $1 in
            --full)
                full_backup
                ;;
            --quick)
                quick_backup
                ;;
            --redis)
                local backup_dir
                backup_dir=$(create_backup_dir "redis")
                backup_redis "$backup_dir"
                ;;
            --models)
                local backup_dir
                backup_dir=$(create_backup_dir "models")
                backup_models "$backup_dir"
                ;;
            --configs)
                local backup_dir
                backup_dir=$(create_backup_dir "configs")
                backup_configs "$backup_dir"
                ;;
            --data)
                local backup_dir
                backup_dir=$(create_backup_dir "data")
                backup_app_data "$backup_dir"
                ;;
            --compress) ;; # read above
            --cleanup)
                shift
                cleanup_backups "${1:-30}"
                ;;
            --list)
                list_backups
                ;;
            --help)
                show_usage
                exit 0
                ;;
            *)
                log "ERROR" "Unknown option: $1"
                show_usage
                exit 1
                ;;
        esac
        shift
    done
}

# Execute main function
main "$@"
