#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Infrastructure as Code: Deploy Browser VM VNC Services
# Uses systemd for proper service management and auto-restart

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}
# #16562: this script copies the worker files into a home directory, with no worker venv and no
# autobot_shared, and the worker now loads no page without both. Stop before touching the node.
echo "ERROR: this script can no longer deploy the browser worker: it installs neither the worker venv nor" >&2
echo "       autobot_shared, and the worker loads no page without them. Deploy it with the Ansible browser" >&2
echo "       role (autobot-slm-backend/ansible/setup-browser-worker.yml), or through the SLM updater." >&2
exit 1

BROWSER_VM_IP="${AUTOBOT_BROWSER_SERVICE_HOST}"
SSH_KEY="${AUTOBOT_SSH_KEY:-$HOME/.ssh/autobot_key}"
BROWSER_USER="${AUTOBOT_SSH_USER:-autobot}"

echo "================================================="
echo "AutoBot Browser VM - IaC Service Deployment"
echo "================================================="
echo ""

# Function to run command on Browser VM
run_on_browser_vm() {
    ssh -i "$SSH_KEY" "$BROWSER_USER@$BROWSER_VM_IP" "$@"
}

# Function to copy file to Browser VM
copy_to_browser_vm() {
    scp -i "$SSH_KEY" "$1" "$BROWSER_USER@$BROWSER_VM_IP:$2"
}

# Step 1: Copy systemd service files
echo "[1/5] Copying systemd service files..."
copy_to_browser_vm "$SCRIPT_DIR/browser-vnc.service" "/tmp/browser-vnc.service"
copy_to_browser_vm "$SCRIPT_DIR/browser-vnc-websockify.service" "/tmp/browser-vnc-websockify.service"
copy_to_browser_vm "$SCRIPT_DIR/browser-playwright.service" "/tmp/browser-playwright.service"
# One canonical server + every module the manifest ships, from autobot-browser-worker (#18549, #21852)
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../../.." && pwd)"
BROWSER_WORKER_DIR="${REPO_ROOT}/autobot-browser-worker"
# shellcheck source=scripts/lib/browser_worker_files.sh
source "${REPO_ROOT}/scripts/lib/browser_worker_files.sh" || {
    echo "FATAL: ${REPO_ROOT}/scripts/lib/browser_worker_files.sh could not be sourced (#21852)" >&2
    exit 1
}
BROWSER_WORKER_FILES="$(browser_worker_files "$REPO_ROOT")" || exit 1
for f in $BROWSER_WORKER_FILES; do
    copy_to_browser_vm "${BROWSER_WORKER_DIR}/${f}" "${f}"
done
echo "✓ Service files copied"

# Step 2: Install services to systemd
echo "[2/5] Installing systemd services..."
# The units ship with the default ports and login methods; the installed ones use the configured ones (#23821, #13148).
VNC_SECURITY_TYPES="$(ssot_vnc_security_types)" || exit 1  # #13148
run_on_browser_vm "sed -i 's|-SecurityTypes [^ ]*|-SecurityTypes ${VNC_SECURITY_TYPES}|' /tmp/browser-vnc.service"
run_on_browser_vm "sed -i 's|-rfbport [0-9]*|-rfbport ${AUTOBOT_VNC_SERVER_PORT}|' /tmp/browser-vnc.service"
run_on_browser_vm "sed -i 's|0\.0\.0\.0:[0-9]*|0.0.0.0:${AUTOBOT_VNC_PORT}|' /tmp/browser-vnc-websockify.service"
run_on_browser_vm "sed -i 's|localhost:[0-9]*|localhost:${AUTOBOT_VNC_SERVER_PORT}|' /tmp/browser-vnc-websockify.service"
run_on_browser_vm "sudo mv /tmp/browser-vnc.service /etc/systemd/system/"
run_on_browser_vm "sudo mv /tmp/browser-vnc-websockify.service /etc/systemd/system/"
run_on_browser_vm "sudo mv /tmp/browser-playwright.service /etc/systemd/system/"
run_on_browser_vm "sudo chmod 644 /etc/systemd/system/browser-*.service"
echo "✓ Services installed"

# Step 3: Reload systemd and enable services
echo "[3/5] Enabling services for auto-start..."
run_on_browser_vm "sudo systemctl daemon-reload"
run_on_browser_vm "sudo systemctl enable browser-vnc.service"
run_on_browser_vm "sudo systemctl enable browser-vnc-websockify.service"
run_on_browser_vm "sudo systemctl enable browser-playwright.service"
echo "✓ Services enabled"

# Step 4: Stop any manual processes
echo "[4/5] Stopping manual processes..."
run_on_browser_vm "pkill -f 'vncserver :1' 2>/dev/null || true"
run_on_browser_vm "pkill -f websockify 2>/dev/null || true"
run_on_browser_vm "pkill -f playwright-server.js 2>/dev/null || true"
sleep 2
echo "✓ Manual processes stopped"

# Step 5: Start services
echo "[5/5] Starting services..."
# The units carry StartLimitBurst/StartLimitIntervalSec: clear any start-limit
# state left by an earlier run, or the start below is refused under set -e.
run_on_browser_vm "sudo systemctl reset-failed browser-vnc.service browser-vnc-websockify.service browser-playwright.service"
run_on_browser_vm "sudo systemctl start browser-vnc.service"
sleep 2
run_on_browser_vm "sudo systemctl start browser-vnc-websockify.service"
run_on_browser_vm "sudo systemctl start browser-playwright.service"
sleep 3
echo "✓ Services started"

echo ""
echo "================================================="
echo "✓ Infrastructure Deployment Complete!"
echo "================================================="
echo ""
echo "Service Status:"
run_on_browser_vm "sudo systemctl status browser-vnc.service browser-vnc-websockify.service browser-playwright.service --no-pager -l" || true
echo ""
echo "Access Points:"
echo "  - VNC Server: $BROWSER_VM_IP:${AUTOBOT_VNC_SERVER_PORT}"
echo "  - noVNC Web:  http://$BROWSER_VM_IP:${AUTOBOT_VNC_PORT}/vnc.html"
echo "  - Playwright: http://$BROWSER_VM_IP:${AUTOBOT_BROWSER_SERVICE_PORT} (headed mode on DISPLAY :1)"
echo ""
echo "Service Management:"
echo "  - View logs:    ssh autobot@$BROWSER_VM_IP 'sudo journalctl -u browser-playwright.service -f'"
echo "  - Restart all:  ssh autobot@$BROWSER_VM_IP 'sudo systemctl restart browser-*.service'"
echo "  - Stop all:     ssh autobot@$BROWSER_VM_IP 'sudo systemctl stop browser-*.service'"
echo ""
