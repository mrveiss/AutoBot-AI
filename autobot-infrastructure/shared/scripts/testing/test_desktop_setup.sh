#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Quick test script for desktop access setup

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../lib/ssot-config.sh" || {
    echo "FATAL: ${SCRIPT_DIR}/../lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    exit 1
}

echo "🧪 Testing desktop access setup requirements..."

echo -n "VNC Server: "
if command -v vncserver >/dev/null 2>&1; then
    echo "✅ Found"
else
    echo "❌ Missing (install with: sudo apt install tigervnc-standalone-server)"
fi

echo -n "Python3: "
if command -v python3 >/dev/null 2>&1; then
    echo "✅ Found"
else
    echo "❌ Missing"
fi

echo -n "Git: "
if command -v git >/dev/null 2>&1; then
    echo "✅ Found"
else
    echo "❌ Missing"
fi

echo -n "XFCE4: "
if command -v xfce4-session >/dev/null 2>&1; then
    echo "✅ Found"
else
    echo "❌ Missing (install with: sudo apt install xfce4)"
fi

# (#14876) This imported the `websockify` PYTHON package, which is declared in
# no requirements file - and which nothing in this repo imports either. Every
# consumer runs the BINARY: api/vnc_manager.py:108, setup_browser_vnc.sh:74 and
# the browser-vnc systemd units all exec /usr/bin/websockify. So the check was
# testing something production does not depend on, while `2>/dev/null` meant a
# broken install and an absent one printed the same reassuring line. It now
# checks what is actually used, the same way every other check in this script
# does.
echo -n "Websockify: "
if command -v websockify >/dev/null 2>&1; then
    echo "✅ Found"
else
    echo "❌ Missing (install with: sudo apt install websockify)"
fi

echo -n "noVNC: "
if [ -d ~/.novnc ]; then
    echo "✅ Found"
else
    echo "⚠️  Will be downloaded automatically"
fi

echo
echo "🚀 Ready to test! Try running:"
echo "   ./run_agent_unified.sh --dev --desktop"
echo
echo "This will:"
echo "   1. Start AutoBot frontend on http://localhost:${AUTOBOT_FRONTEND_PORT}"
echo "   2. Start VNC server with XFCE4 desktop"
echo "   3. Start noVNC web client on http://localhost:${AUTOBOT_VNC_PORT}"
echo "   4. Auto-open both in browser tabs"
echo "   5. Use password 'autobot' for VNC connection"
