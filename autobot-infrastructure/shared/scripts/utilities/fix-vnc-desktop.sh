#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Fix VNC to show actual desktop environment
# Run with: sudo bash fix-vnc-desktop.sh

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The library loads .env into this shell. The account is what the caller says, so an .env value must not replace it.
_caller_vnc_user="${VNC_USER:-}" _caller_autobot_vnc_user="${AUTOBOT_VNC_USER:-}"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    exit 1
}
VNC_USER="${_caller_vnc_user}" AUTOBOT_VNC_USER="${_caller_autobot_vnc_user}"
VNC_SECURITY_TYPES="$(ssot_vnc_security_types)" || exit 1  # #13148

# #14036: resolve the VNC user ONCE, here, in the shell.
#
# The unit heredocs below are quoted (<< 'EOF'), which disables parameter
# expansion, so a ${...} written inside one lands in the unit file verbatim.
# systemd has no bash-style :- default syntax, so `User=${VNC_USER}`
# is not a valid directive value and the unit is broken on every run.
#
# $USER is not usable here either: this script is run with sudo, so $USER is
# root and the paths resolved to /home/root.
#
# #14314: VNC_USER is canonical — the ansible vnc role
# (autobot-slm-backend/ansible/roles/vnc/defaults/main.yml) resolves the same
# name. AUTOBOT_VNC_USER remains a deprecated alias for one release, since an
# existing host may already have only it set; VNC_USER wins when both are set.
#
# #14319: default changed from 'autobot' (the SSH/ansible operational
# identity) to 'autobot-vnc' (VNC's own dedicated service account). The
# emergency admin safety-net account is rejected outright below, whatever
# the default is — see autobot-slm-backend/ansible/roles/vnc/tasks/main.yml
# for why it must never run VNC.
if [ -n "${VNC_USER:-}" ]; then
    : # already set by the caller — keep it
elif [ -n "${AUTOBOT_VNC_USER:-}" ]; then
    VNC_USER="$AUTOBOT_VNC_USER"
else
    VNC_USER="autobot-vnc"
fi

if [ "${VNC_USER}" = "autobot_admin" ]; then
    echo "ERROR: VNC_USER=autobot_admin — the emergency admin safety-net account is rejected (#14319)." >&2
    echo "Set VNC_USER to a different account, or unset it to use the default (autobot-vnc)." >&2
    exit 1
fi

VNC_HOME="/home/${VNC_USER}"

if ! id "${VNC_USER}" &>/dev/null; then
    echo "ERROR: account '${VNC_USER}' does not exist." >&2
    echo "Run the ansible vnc role first (autobot-slm-backend/ansible/roles/vnc) —" >&2
    echo "it creates the dedicated VNC service account — or set VNC_USER to an" >&2
    echo "existing account." >&2
    exit 1
fi

# Asked before anything is stopped: without one of these the desktop would not come back.
for program in openssl vncpasswd /usr/bin/tigervncserver /usr/bin/websockify; do
    command -v "${program}" >/dev/null || {
        echo "ERROR: ${program} is not installed; nothing was changed." >&2
        exit 1
    }
done

echo "Setting up VNC with XFCE desktop..."

# Stop existing services
systemctl stop novnc.service x11vnc.service xvfb.service 2>/dev/null || true

# Kill any existing VNC servers
pkill -9 Xvfb 2>/dev/null || true
pkill -9 x11vnc 2>/dev/null || true
pkill -9 Xtigervnc 2>/dev/null || true

# Create proper xstartup for XFCE
mkdir -p ${VNC_HOME}/.vnc
cat > ${VNC_HOME}/.vnc/xstartup << 'EOF'
#!/bin/bash
unset SESSION_MANAGER
unset DBUS_SESSION_BUS_ADDRESS

# Start dbus
eval $(dbus-launch --sh-syntax)
export DBUS_SESSION_BUS_ADDRESS

# Set background
xsetroot -solid "#2E3440" &

# Start XFCE desktop
exec startxfce4
EOF
chmod +x ${VNC_HOME}/.vnc/xstartup
chown "${VNC_USER}:${VNC_USER}" ${VNC_HOME}/.vnc/xstartup

# Create VNC password (random, displayed once)
VNC_PASS=$(openssl rand -base64 12 | tr -dc 'a-zA-Z0-9' | head -c 16)
# Written beside the old file (mktemp makes it mode 600) and moved over it, so a failure leaves the old password.
PASSWD_NEW="$(mktemp "${VNC_HOME}/.vnc/passwd.XXXXXX")"
trap 'rm -f "${PASSWD_NEW}"' EXIT
echo "$VNC_PASS" | vncpasswd -f > "${PASSWD_NEW}"
[ -s "${PASSWD_NEW}" ] || { echo "ERROR: vncpasswd wrote no password; the old one is kept." >&2; exit 1; }
chown "${VNC_USER}:${VNC_USER}" "${PASSWD_NEW}"
mv -f "${PASSWD_NEW}" "${VNC_HOME}/.vnc/passwd"
echo "Generated VNC password: $VNC_PASS"

# Create TigerVNC service (runs its own X server with desktop)
cat > /etc/systemd/system/tigervnc.service << EOF
[Unit]
Description=TigerVNC Server with XFCE Desktop
After=network.target

[Service]
Type=simple
User=${VNC_USER}
Group=${VNC_USER}
Environment=HOME=/home/${VNC_USER}
WorkingDirectory=/home/${VNC_USER}
ExecStart=/usr/bin/tigervncserver -fg -geometry 1920x1080 -depth 24 -SecurityTypes ${VNC_SECURITY_TYPES} -passwd ${VNC_HOME}/.vnc/passwd -xstartup ${VNC_HOME}/.vnc/xstartup :1
ExecStop=/usr/bin/tigervncserver -kill :1
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# Update noVNC to connect to TigerVNC (port 5901 for display :1)
# #13076: /opt/novnc, matching autobot-slm-backend/ansible/roles/vnc/defaults/
# main.yml novnc_path — NOT the distro /usr/share/novnc, which roles/vnc
# removes (#13069) and which otherwise serves a stale pre-VeNCrypt client
# (#13060). This script does not install noVNC itself; run the vnc role (or
# an equivalent pinned install) first so /opt/novnc exists.
# Node TLS dir: a pinned copy of env_registry_tls.DEFAULT_TLS_REMOTE_CERT_DIR (#19366).
TLS_REMOTE_CERT_DIR="${AUTOBOT_TLS_REMOTE_CERT_DIR:-/etc/autobot/certs}"
NOVNC_PORT="${AUTOBOT_VNC_PORT}"  # set by ssot-config.sh; named here because the unit below may use only what this script assigns
cat > /etc/systemd/system/novnc.service << EOF
[Unit]
Description=noVNC Web Interface
After=tigervnc.service
Requires=tigervnc.service

[Service]
Type=simple
User=${VNC_USER}
Group=${VNC_USER}
WorkingDirectory=/opt/novnc
ExecStart=/usr/bin/websockify --web /opt/novnc \\
    --cert=${TLS_REMOTE_CERT_DIR}/server-cert.pem \\
    --key=${TLS_REMOTE_CERT_DIR}/server-key.pem \\
    --ssl-only \\
    localhost:${NOVNC_PORT} localhost:5901
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# Disable old services
systemctl disable xvfb.service x11vnc.service 2>/dev/null || true

echo "Reloading systemd..."
systemctl daemon-reload

echo "Enabling services..."
systemctl enable tigervnc.service novnc.service

echo "Starting TigerVNC..."
systemctl start tigervnc.service
sleep 3

echo "Starting noVNC..."
systemctl start novnc.service
sleep 2

echo ""
echo "Checking status..."
systemctl status tigervnc.service --no-pager -l || true
echo "---"
systemctl status novnc.service --no-pager -l || true

echo ""
echo "Checking ports..."
ss -tlnp | grep -E "5901|${NOVNC_PORT}" || echo "Waiting for ports..."

echo ""
echo "Done! Access noVNC at http://localhost:${NOVNC_PORT}"
echo "VNC password was displayed during setup (search output above)"
