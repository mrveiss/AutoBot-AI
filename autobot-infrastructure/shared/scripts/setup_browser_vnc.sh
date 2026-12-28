#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Automated VNC setup for Browser VM — headed Playwright mode (#1939)
# Uses VncAuth (password-protected). Requires vncpasswd to be set.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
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

echo "========================================="
echo "AutoBot Browser VM VNC Setup (Secure)"
echo "========================================="
echo ""

run_on_browser_vm() {
    ssh -i "$SSH_KEY" "$BROWSER_USER@$BROWSER_VM_IP" "$@"
}

# Step 1: Check if VNC components are installed
echo "[1/7] Checking VNC installation..."
# (#17387) `^ii` anchors this on the INSTALLED state. An unanchored grep of
# `dpkg -l` also matches a package in `rc` state -- removed but not purged --
# which would report VNC as present on a VM that has none, and the script would
# go on to configure a server that is not there.
if run_on_browser_vm "dpkg -l tigervnc-standalone-server 2>/dev/null | grep -q '^ii'"; then
    echo "  TigerVNC already installed"
else
    echo "  TigerVNC not found - please run installation first"
    exit 1
fi

# Step 2: Verify VNC password is set
echo "[2/7] Verifying VNC password..."
if run_on_browser_vm "test -f /home/autobot/.vnc/passwd"; then
    echo "  VNC password file exists"
else
    echo "  VNC password not set. Setting now..."
    echo "  (You will be prompted to enter a VNC password)"
    run_on_browser_vm "mkdir -p /home/autobot/.vnc && vncpasswd /home/autobot/.vnc/passwd"
fi

# Before the cleanup: a wrong list must not stop a desktop that runs.
VNC_SECURITY_TYPES="$(ssot_vnc_security_types)" || exit 1  # #13148

# Step 3: Kill any existing VNC servers
echo "[3/7] Cleaning up existing VNC sessions..."
run_on_browser_vm "vncserver -kill :1 2>/dev/null || true"
run_on_browser_vm "pkill -9 websockify 2>/dev/null || true"
echo "  Cleanup complete"

# Step 4: Start VNC server with password auth
echo "[4/7] Starting VNC server on display :1 (VncAuth)..."
run_on_browser_vm "/usr/bin/vncserver :1 \
    -localhost no \
    -SecurityTypes ${VNC_SECURITY_TYPES} \
    -rfbport ${AUTOBOT_VNC_SERVER_PORT} \
    -geometry 1920x1080 \
    -depth 24"
echo "  VNC server started on :1 (port ${AUTOBOT_VNC_SERVER_PORT}, password-protected)"

# Step 5: Start websockify for noVNC access
# #13076: web root is /opt/novnc, matching autobot-slm-backend/ansible/roles/
# vnc/defaults/main.yml novnc_path — NOT the distro /usr/share/novnc, which
# roles/vnc removes (#13069) and which otherwise serves a stale pre-VeNCrypt
# client (#13060). This script does not install noVNC itself; run the vnc role
# (or an equivalent pinned install) first so /opt/novnc exists.
# Node TLS dir: a pinned copy of env_registry_tls.DEFAULT_TLS_REMOTE_CERT_DIR (#19366).
TLS_REMOTE_CERT_DIR="${AUTOBOT_TLS_REMOTE_CERT_DIR:-/etc/autobot/certs}"
echo "[5/7] Starting websockify for noVNC..."
run_on_browser_vm "nohup /usr/bin/websockify \
    --web ${AUTOBOT_NOVNC_PATH:-/opt/novnc} \
    --cert=${TLS_REMOTE_CERT_DIR}/server-cert.pem \
    --key=${TLS_REMOTE_CERT_DIR}/server-key.pem \
    --ssl-only \
    localhost:${AUTOBOT_VNC_PORT} \
    localhost:${AUTOBOT_VNC_SERVER_PORT} \
    > /tmp/websockify.log 2>&1 &"
sleep 2
echo "  websockify started on port ${AUTOBOT_VNC_PORT}"

# Step 6: Configure Playwright for headed mode
echo "[6/7] Configuring Playwright for headed mode..."
run_on_browser_vm "cd /home/autobot && cat > .env << 'ENVEOF'
# Playwright configuration - headed mode for VNC visibility
HEADLESS=false
DISPLAY=:1
ENVEOF"
echo "  Playwright configured for headed mode on DISPLAY :1"

# Step 7: Restart Playwright server
echo "[7/7] Restarting Playwright server..."
run_on_browser_vm "pkill -f playwright-server.js 2>/dev/null || true"
# One canonical server + every module the manifest ships, from autobot-browser-worker (#18549, #21852)
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
# shellcheck source=scripts/lib/browser_worker_files.sh
source "${REPO_ROOT}/scripts/lib/browser_worker_files.sh" || {
    echo "FATAL: ${REPO_ROOT}/scripts/lib/browser_worker_files.sh could not be sourced (#21852)" >&2
    exit 1
}
BROWSER_WORKER_FILES="$(browser_worker_files "$REPO_ROOT")" || exit 1
for f in $BROWSER_WORKER_FILES; do
    scp -i "$SSH_KEY" "${REPO_ROOT}/autobot-browser-worker/${f}" "$BROWSER_USER@$BROWSER_VM_IP:${f}"
done
run_on_browser_vm "cd /home/autobot && mkdir -p logs && \
    nohup node playwright-server.js > logs/playwright.log 2>&1 &"
sleep 3
echo "  Playwright server restarted"

echo ""
echo "========================================="
echo "  Browser VM VNC Setup Complete!"
echo "========================================="
echo ""
echo "VNC Access (password-protected):"
echo "  - VNC Server: $BROWSER_VM_IP:${AUTOBOT_VNC_SERVER_PORT}"
echo "  - noVNC Web:  http://$BROWSER_VM_IP:${AUTOBOT_VNC_PORT}/vnc.html"
echo ""
echo "Playwright:"
echo "  - API Server: http://$BROWSER_VM_IP:${AUTOBOT_BROWSER_SERVICE_PORT}"
echo "  - Mode: Headed (visible browser on VNC)"
echo ""
