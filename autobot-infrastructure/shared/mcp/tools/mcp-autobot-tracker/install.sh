#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0

# AutoBot MCP Tracker Installation Script
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "$SCRIPT_DIR/../../../scripts/lib/ssot-config.sh" || {
    echo "FATAL: $SCRIPT_DIR/../../../scripts/lib/ssot-config.sh could not be sourced -- refusing to run on hardcoded config fallbacks (#14172)" >&2
    return 1 2>/dev/null || exit 1
}

source "$SCRIPT_DIR/redis-env.sh" || exit 1
source "$SCRIPT_DIR/claude-config.sh" || exit 1

echo "Installing AutoBot MCP Tracker..."

# This script sits in the tracker directory, wherever it is run from.
cd "$SCRIPT_DIR"

# Install dependencies
echo "📦 Installing Node.js dependencies..."
npm install --include=dev  # the build needs tsc, and the built server imports `tail`

# Build the TypeScript project
echo "🔨 Building TypeScript project..."
npm run build

# Create log directories if they don't exist
echo "📁 Creating log directories..."
mkdir -p "$MCP_TRACKER_LOG_DIR"
touch "$MCP_TRACKER_LOG_DIR/backend.log" "$MCP_TRACKER_LOG_DIR/frontend.log" "$MCP_TRACKER_LOG_DIR/redis.log"

# The settings, password included, go to a file only this user can read, never into the unit.
ENV_FILE="$SCRIPT_DIR/redis.env"
tracker_write_env_file "$ENV_FILE"

# Create systemd service file
echo "⚙️ Creating systemd service file..."
SERVICE_FILE="/etc/systemd/system/autobot-mcp-tracker.service"
INSTALL_DIR="$(pwd)"

sudo tee "$SERVICE_FILE" > /dev/null << EOF
[Unit]
Description=AutoBot MCP Tracker Service
After=network.target
Wants=network.target

[Service]
Type=simple
User=$(whoami)
Group=$(id -gn)
WorkingDirectory=$INSTALL_DIR
ExecStart=$(which node) $INSTALL_DIR/dist/index.js
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal
SyslogIdentifier=autobot-mcp-tracker

# Environment variables
Environment=NODE_ENV=production
EnvironmentFile=$ENV_FILE

[Install]
WantedBy=multi-user.target
EOF

# Reload systemd and enable service
echo "🔄 Enabling systemd service..."
sudo systemctl daemon-reload
sudo systemctl enable autobot-mcp-tracker.service

# Create Claude Desktop configuration
echo "🖥️ Configuring Claude Desktop MCP..."

# Determine OS and Claude config location
if [[ "$OSTYPE" == "darwin"* ]]; then
    # macOS
    CLAUDE_CONFIG_DIR="$HOME/Library/Application Support/Claude"
elif [[ "$OSTYPE" == "linux-gnu"* ]]; then
    # Linux
    CLAUDE_CONFIG_DIR="$HOME/.config/Claude"
else
    echo "⚠️ Warning: Unknown OS type, using Linux config path"
    CLAUDE_CONFIG_DIR="$HOME/.config/Claude"
fi

mkdir -p "$CLAUDE_CONFIG_DIR"

# Create or update claude_desktop_config.json
CONFIG_FILE="$CLAUDE_CONFIG_DIR/claude_desktop_config.json"
echo "📝 Writing the Claude Desktop config..."
tracker_configure_claude "$CONFIG_FILE" "$(which node)" "$INSTALL_DIR/dist/index.js" ||
    echo "⚠️ Could not update $CONFIG_FILE; it was not replaced"

# Create management scripts
echo "🛠️ Creating management scripts..."

# Start script
cat > start-mcp-tracker.sh << 'EOF'
#!/bin/bash
echo "🚀 Starting AutoBot MCP Tracker..."
sudo systemctl start autobot-mcp-tracker.service
sleep 2
sudo systemctl status autobot-mcp-tracker.service --no-pager
EOF

# Stop script
cat > stop-mcp-tracker.sh << 'EOF'
#!/bin/bash
echo "🛑 Stopping AutoBot MCP Tracker..."
sudo systemctl stop autobot-mcp-tracker.service
sudo systemctl status autobot-mcp-tracker.service --no-pager
EOF

# Status script
cat > status-mcp-tracker.sh << 'EOF'
#!/bin/bash
echo "📊 AutoBot MCP Tracker Status:"
echo "================================"
sudo systemctl status autobot-mcp-tracker.service --no-pager
echo ""
echo "📝 Recent logs:"
echo "================================"
journalctl -u autobot-mcp-tracker.service --no-pager -n 20
EOF

# Logs script
cat > logs-mcp-tracker.sh << 'EOF'
#!/bin/bash
echo "📖 Following AutoBot MCP Tracker logs..."
journalctl -u autobot-mcp-tracker.service -f
EOF

# Test script
cat > test-mcp-tracker.sh << 'EOF'
#!/bin/bash
echo "🧪 Testing AutoBot MCP Tracker..."
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1

# Test Redis connection, with the settings the service uses
echo "Testing Redis connection..."
set -a
# shellcheck source=/dev/null
. ./redis.env || exit 1
set +a
if node -e "require('./connection.cjs').pingRedis(require('redis').createClient).catch((e) => { console.error(e.message); process.exit(1); })"; then
    echo "✅ Redis connection successful"
else
    echo "❌ Redis connection failed"
    exit 1
fi

# Test service status
echo "Testing service status..."
if sudo systemctl is-active --quiet autobot-mcp-tracker.service; then
    echo "✅ Service is running"
else
    echo "❌ Service is not running"
    echo "Starting service..."
    sudo systemctl start autobot-mcp-tracker.service
    sleep 3
    if sudo systemctl is-active --quiet autobot-mcp-tracker.service; then
        echo "✅ Service started successfully"
    else
        echo "❌ Failed to start service"
        exit 1
    fi
fi

echo "🎉 All tests passed!"
EOF

# Make scripts executable
chmod +x *.sh

# dev-run.sh is checked in and reads redis-env.sh; the chmod above covers it (#19389).

echo "✅ Installation complete!"
echo ""
echo "📋 Next steps:"
echo "1. Start the service: ./start-mcp-tracker.sh"
echo "2. Check status: ./status-mcp-tracker.sh"
echo "3. Test functionality: ./test-mcp-tracker.sh"
echo "4. Restart Claude Desktop to load the new MCP server"
echo ""
echo "🔧 Management commands:"
echo "  - Start: ./start-mcp-tracker.sh"
echo "  - Stop: ./stop-mcp-tracker.sh"
echo "  - Status: ./status-mcp-tracker.sh"
echo "  - Logs: ./logs-mcp-tracker.sh"
echo "  - Test: ./test-mcp-tracker.sh"
echo "  - Dev mode: ./dev-run.sh"
echo ""
echo "📖 Claude Desktop config located at: $CONFIG_FILE"
echo "🔧 Service file located at: $SERVICE_FILE"
echo ""
echo "🚀 Ready to track your AutoBot conversations and correlate errors!"
