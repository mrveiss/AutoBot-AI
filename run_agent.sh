#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0

# Script to run the AutoBot application with backend and frontend components

# Refuse to run as root. Everything below writes __pycache__, logs and build
# artifacts into the project tree; under sudo those become root-owned and can no
# longer be removed by the owning user — which also breaks `git worktree remove`
# and leaves a half-deleted worktree behind (#13092). The handful of operations
# that genuinely need elevation call sudo explicitly themselves.
if [ "$(id -u)" -eq 0 ]; then
    echo "❌ Do not run this script as root (or through sudo)."
    echo "   It writes build artifacts into the project tree; as root they become"
    echo "   root-owned and undeletable by your user."
    echo "   The steps that need elevation invoke sudo on their own."
    exit 1
fi

# Resolve the project root from THIS script's location rather than a hard-coded
# install path. An explicit AUTOBOT_PROJECT_ROOT still wins. A deployed install
# resolves to its own directory automatically, so behaviour there is unchanged;
# previously, running from a checkout or worktree operated on the live install
# instead — including `rm -rf` of its frontend node_modules (#13092).
PROJECT_ROOT="${AUTOBOT_PROJECT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
if [ ! -d "$PROJECT_ROOT" ]; then
    echo "❌ Project root does not exist: $PROJECT_ROOT"
    exit 1
fi
echo "📁 Project root: $PROJECT_ROOT"

# Parse command line arguments
TEST_MODE=false
START_ALL_CONTAINERS=false
while [[ $# -gt 0 ]]; do
    case $1 in
        --test-mode)
            TEST_MODE=true
            shift
            ;;
        --all-containers)
            START_ALL_CONTAINERS=true
            shift
            ;;
        *)
            echo "Unknown option: $1"
            echo "Usage: $0 [--test-mode] [--all-containers]"
            echo "  --test-mode       Run in test mode with additional checks"
            echo "  --all-containers  Start all containers (Redis, NPU, AI Stack, Playwright)"
            exit 1
            ;;
    esac
done

echo "Starting AutoBot application..."

# Enhanced cleanup function with better signal handling
cleanup() {
    echo "Received signal. Terminating all processes..."

    # Kill processes by PID if they were started in background
    if [ ! -z "$BACKEND_PID" ]; then
        echo "Terminating backend process (PID: $BACKEND_PID)..."
        kill -TERM "$BACKEND_PID" 2>/dev/null
        sleep 1
        kill -9 "$BACKEND_PID" 2>/dev/null
    fi

    if [ ! -z "$FRONTEND_PID" ]; then
        echo "Terminating frontend process (PID: $FRONTEND_PID)..."
        kill -TERM "$FRONTEND_PID" 2>/dev/null
        sleep 1
        kill -9 "$FRONTEND_PID" 2>/dev/null
    fi

    # Ensure all processes listening on our ports are killed. Routed through
    # the fixed root-owned wrapper (#14412 review) -- sudoers names only its
    # exact subcommands, never bare lsof/kill, which would cover every PID
    # and every process on the host.
    echo "Ensuring all processes on ports 8001 and 5173 are terminated..."
    sudo /opt/autobot/bin/autobot-cleanup-port kill-port backend 2>/dev/null
    sudo /opt/autobot/bin/autobot-cleanup-port kill-port frontend 2>/dev/null

    # Kill any remaining uvicorn processes
    echo "Killing any remaining uvicorn processes..."
    sudo /opt/autobot/bin/autobot-cleanup-port kill-uvicorn 2>/dev/null

    # Kill any remaining child processes of this script
    echo "Killing any remaining child processes of this script..."
    pkill -P $$ -f "npm run dev" 2>/dev/null
    # The above pkill for uvicorn should cover this, but keeping for robustness
    # pkill -P $$ -f "uvicorn" 2>/dev/null

    echo "All processes terminated."
    exit 0
}

# Trap multiple signals for robust cleanup
trap cleanup SIGINT SIGTERM SIGQUIT

# Enhanced port cleanup function. Routed through the fixed root-owned wrapper
# (#14412 review) -- port_name is one of the wrapper's own fixed subcommand
# tokens (backend/frontend), never a raw port number reaching lsof/kill.
cleanup_port() {
    local port=$1
    local service_name=$2
    local port_name=$3

    echo "Stopping any existing $service_name processes on port $port..."
    sudo /opt/autobot/bin/autobot-cleanup-port kill-port "$port_name" 2>/dev/null
    echo "$service_name processes on port $port terminated."
}

# Clean up ports before starting
cleanup_port 8001 "backend" backend
cleanup_port 5173 "frontend" frontend


# Ensure user is in docker group and docker command is accessible
if ! id -nG "$USER" | grep -qw "docker"; then
    echo "Adding user '$USER' to the 'docker' group..."
    sudo usermod -aG docker "$USER" || { echo "❌ Failed to add user to docker group."; exit 1; }
    echo "✅ User '$USER' added to 'docker' group. Please log out and log back in for changes to take effect."
    echo "You may need to run 'newgrp docker' or restart your terminal for changes to apply immediately."
    exit 1 # Exit to prompt user to re-login
fi

# Start all required Docker containers (from docker-compose)
echo "Starting all required Docker containers..."

# If --all-containers flag is set, use the comprehensive startup script
if [ "$START_ALL_CONTAINERS" = true ]; then
    echo "🚀 Starting ALL containers (Redis, NPU, AI Stack, Playwright)..."
    ./scripts/deployment/start_all_containers.sh || {
        echo "❌ Failed to start all containers."
        exit 1
    }
else
    echo "📦 Starting essential containers only (Redis, NPU, Playwright)..."
fi

# Start Redis Stack
echo "🔄 Starting Redis Stack..."
if docker ps --format '{{.Names}}' | grep -q '^autobot-redis$'; then
    echo "✅ 'autobot-redis' container is already running."
elif docker ps -a --format '{{.Names}}' | grep -q '^autobot-redis$'; then
    echo "🔄 Starting existing 'autobot-redis' container..."
    docker start autobot-redis || {
        echo "❌ Failed to start existing Redis container. Removing and recreating..."
        docker rm autobot-redis
        docker-compose -f docker/compose/docker-compose.hybrid.yml up -d autobot-redis || {
            echo "❌ Failed to recreate Redis Stack container."
            exit 1
        }
    }
    echo "✅ 'autobot-redis' container started."
else
    docker-compose -f docker/compose/docker-compose.hybrid.yml up -d autobot-redis || {
        echo "❌ Failed to start Redis Stack container via docker-compose."
        exit 1
    }
    echo "✅ 'autobot-redis' container started."
fi

# Start NPU Worker (optional but recommended for performance)
echo "🔄 Starting NPU Worker..."
if docker ps --format '{{.Names}}' | grep -q '^autobot-npu-worker$'; then
    echo "✅ 'autobot-npu-worker' container is already running."
elif docker ps -a --format '{{.Names}}' | grep -q '^autobot-npu-worker$'; then
    echo "🔄 Starting existing 'autobot-npu-worker' container..."
    docker start autobot-npu-worker || {
        echo "⚠️  Warning: Failed to start existing NPU Worker. Continuing without NPU acceleration."
        # Don't exit - NPU worker is optional
    }
else
    docker-compose -f docker/compose/docker-compose.hybrid.yml up -d autobot-npu-worker || {
        echo "⚠️  Warning: Failed to start NPU Worker container. Continuing without NPU acceleration."
        # Don't exit - NPU worker is optional
    }
fi

# Wait for containers to be ready
echo "⏳ Waiting for containers to be ready..."
sleep 5

# Check Redis health
echo "🔍 Checking Redis health..."
for i in {1..10}; do
    if docker exec autobot-redis redis-cli ping >/dev/null 2>&1; then
        echo "✅ Redis is ready."
        break
    fi
    echo "⏳ Waiting for Redis... (attempt $i/10)"
    sleep 2
done

# Check NPU Worker health (if running)
if docker ps --format '{{.Names}}' | grep -q '^autobot-npu-worker$'; then
    echo "🔍 Checking NPU Worker health..."
    for i in {1..10}; do
        if curl -sf http://localhost:8081/health >/dev/null 2>&1; then
            echo "✅ NPU Worker is ready."
            break
        fi
        echo "⏳ Waiting for NPU Worker... (attempt $i/10)"
        sleep 2
    done
fi

# Start Playwright Service Docker container
echo "Starting Playwright Service Docker container..."

# Ensure playwright-server.js exists and is a file
if [ ! -f "$PROJECT_ROOT/playwright-server.js" ]; then
    echo "⚠️  playwright-server.js not found in project root. Checking for it..."
    if [ -f "$PROJECT_ROOT/autobot-browser-worker/playwright-server.js" ]; then
        echo "📋 Copying playwright-server.js from autobot-browser-worker..."
        # shellcheck source=scripts/lib/browser_worker_files.sh
        source "$PROJECT_ROOT/scripts/lib/browser_worker_files.sh" || {
            echo "FATAL: $PROJECT_ROOT/scripts/lib/browser_worker_files.sh could not be sourced" >&2
            exit 1
        }
        BROWSER_WORKER_FILES="$(browser_worker_files "$PROJECT_ROOT")" || exit 1
        while IFS= read -r f; do
            cp "$PROJECT_ROOT/autobot-browser-worker/$f" "$PROJECT_ROOT/"
        done <<< "$BROWSER_WORKER_FILES"
    else
        echo "❌ playwright-server.js not found. Playwright container cannot start."
        echo "   Please ensure playwright-server.js exists in the project root."
    fi
fi

# Check for Playwright container (either name)
PLAYWRIGHT_CONTAINER=""
if docker ps -a --format '{{.Names}}' | grep -q '^autobot-playwright-vnc$'; then
    PLAYWRIGHT_CONTAINER="autobot-playwright-vnc"
elif docker ps -a --format '{{.Names}}' | grep -q '^autobot-playwright$'; then
    PLAYWRIGHT_CONTAINER="autobot-playwright"
fi

if [ -n "$PLAYWRIGHT_CONTAINER" ]; then
    # #16562: `docker compose up -d`, never `docker start`: a container made before the egress proxy has
    # neither its mount nor its sidecar, and compose recreates it when the file has changed.
    PLAYWRIGHT_COMPOSE_DIR="$PROJECT_ROOT/autobot-infrastructure/shared/docker/compose"
    PLAYWRIGHT_COMPOSE="$PLAYWRIGHT_COMPOSE_DIR/docker-compose.playwright.yml"
    if [ "$PLAYWRIGHT_CONTAINER" = "autobot-playwright-vnc" ]; then
        PLAYWRIGHT_COMPOSE="$PLAYWRIGHT_COMPOSE_DIR/docker-compose.playwright-vnc.yml"
    fi
    PLAYWRIGHT_ENV_ARGS=()
    if [ -f "$PROJECT_ROOT/docker/.env.secrets" ]; then
        PLAYWRIGHT_ENV_ARGS=(--env-file "$PROJECT_ROOT/docker/.env.secrets")
    fi
    docker compose "${PLAYWRIGHT_ENV_ARGS[@]}" -f "$PLAYWRIGHT_COMPOSE" up -d || {
        # A running container may keep the backend starting only if it says its egress guard runs.
        if curl -sf --max-time 5 "http://localhost:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}/health" 2>/dev/null \
            | grep -q '"egress_guard":"running"'; then
            echo "⚠️  Could not update '$PLAYWRIGHT_CONTAINER'; continuing with the running container."
        else
            echo "❌ Failed to bring up '$PLAYWRIGHT_CONTAINER' with its egress guard."
            echo "   A container created outside this compose file has to be removed once. Recreate it with:"
            echo "   docker rm -f $PLAYWRIGHT_CONTAINER"
            echo "   docker compose ${PLAYWRIGHT_ENV_ARGS[*]} -f $PLAYWRIGHT_COMPOSE up -d"
            echo "   then run this script again. The VNC worker needs docker/.env.secrets first:"
            echo "   bash docker/generate-secrets.sh"
            exit 1
        fi
    }

    # Wait for service to be ready
    echo "⏳ Waiting for Playwright service to be ready..."
    for i in {1..15}; do
        if curl -sf "http://localhost:${AUTOBOT_BROWSER_SERVICE_PORT:-9001}/health" > /dev/null 2>&1; then
            echo "✅ Playwright service is ready."
            break
        fi
        echo "⏳ Waiting for Playwright service... (attempt $i/15)"
        sleep 2
    done
else
    echo "❌ Playwright container not found. Please run setup_agent.sh to deploy it."
    echo "   Or manually start the VNC-enabled container with:"
    echo "   docker compose --env-file docker/.env.secrets -f autobot-infrastructure/shared/docker/compose/docker-compose.playwright-vnc.yml up -d"
    echo "   (VNC_PASSWORD comes from docker/.env.secrets; create it with: bash docker/generate-secrets.sh)"
    exit 1
fi

# Start backend (FastAPI) in background using uvicorn
echo "Starting FastAPI backend on port 8001..."
uvicorn main:app --host 0.0.0.0 --port 8001 --log-level debug &
BACKEND_PID=$!

# Give backend time to start and bind to port
sleep 5 # Increased sleep to allow more time for startup

# Check if backend process is running
if ! ps -p $BACKEND_PID > /dev/null; then
  echo "Error: Backend process (PID: $BACKEND_PID) failed to start. Check logs for details."
  cleanup
  exit 1
fi

# Wait for backend to listen on port 8001
echo "Waiting for backend to listen on port 8001..."
TIMEOUT=120 # Increased timeout to 120 seconds
for i in $(seq 1 $TIMEOUT); do
    # Check if the uvicorn process is still running
    if ! ps -p $BACKEND_PID > /dev/null; then
        echo "Error: Backend process (PID: $BACKEND_PID) died unexpectedly."
        cleanup
        exit 1
    fi

    # Check if the port is listening
    if sudo netstat -tlnp | grep -q ":8001"; then
        echo "Backend is listening on port 8001."
        break
    fi

    if [ $i -eq $TIMEOUT ]; then
        echo "Error: Backend did not start listening on port 8001 within $TIMEOUT seconds."
        cleanup
        exit 1
    fi
    sleep 1
done

echo "Backend started successfully (PID: $BACKEND_PID)"

# Check for frontend server on port 5173
echo "Checking for Vite frontend server on port 5173..."
lsof -i :5173 -t | xargs kill -9 2>/dev/null
echo "Existing Vite server terminated."

# Start frontend (Vite with Vue)
echo "Starting Vite frontend server..."
echo "Cleaning frontend build artifacts and cache..."
rm -rf "$PROJECT_ROOT/autobot-slm-frontend/node_modules" "$PROJECT_ROOT/autobot-slm-frontend/.vite"
cd "$PROJECT_ROOT/autobot-slm-frontend" && npm install --force && npm run build && npm run dev &
FRONTEND_PID=$!
cd "$PROJECT_ROOT" || exit 1

# Check if frontend started successfully
sleep 5
if ! ps -p $FRONTEND_PID > /dev/null; then
  echo "Error: Frontend failed to start. Check logs for details."
  cleanup
  exit 1
fi

echo "AutoBot application started."
echo "Backend available at http://localhost:8001/ (PID: $BACKEND_PID)"
echo "Frontend available at http://localhost:5173/ (PID: $FRONTEND_PID)"
echo "Press Ctrl+C to stop all processes."

# Wait for Ctrl+C
wait
