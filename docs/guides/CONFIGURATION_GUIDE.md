# AutoBot Configuration Guide

## 🎯 Overview

Hosts, ports and TLS of the services are set with environment variables, in the shell or in the `.env` file at the project root. The variables on this page are the common ones; [ENV_VARS.md](../developer/ENV_VARS.md) says how to print the whole list.

## 🔧 Environment Variables

### Host Configuration
```bash
# Service Hosts (where each service runs)
AUTOBOT_OLLAMA_HOST=127.0.0.2          # Ollama AI service
AUTOBOT_BACKEND_HOST=127.0.0.3         # AutoBot backend
AUTOBOT_FRONTEND_HOST=127.0.0.3        # Frontend dev server
AUTOBOT_REDIS_HOST=127.0.0.7           # Redis database
AUTOBOT_BROWSER_SERVICE_HOST=127.0.0.4 # Playwright/browser automation service
AUTOBOT_NPU_WORKER_HOST=127.0.0.5      # NPU worker
AUTOBOT_AI_STACK_HOST=127.0.0.6        # AI stack
```

Two services take a whole address instead of a host and a port:
```bash
LMSTUDIO_HOST=http://127.0.0.2:1234            # LM Studio
AUTOBOT_LOG_VIEWER_URL=http://127.0.0.1:5341   # Log viewer
```

### Port Configuration
```bash
# Service Ports
AUTOBOT_BACKEND_PORT=8001              # Backend API
AUTOBOT_FRONTEND_PORT=5173             # Frontend dev
AUTOBOT_OLLAMA_PORT=11434              # Ollama API
AUTOBOT_REDIS_PORT=6379                # Redis
AUTOBOT_BROWSER_SERVICE_PORT=9001      # Playwright/browser automation service
AUTOBOT_VNC_PORT=6080                  # VNC web interface
AUTOBOT_NPU_WORKER_PORT=8081           # NPU worker
AUTOBOT_AI_STACK_PORT=8080             # AI stack
```

### HTTPS and TLS
There is no setting for the protocol itself. It follows from the TLS switches:
```bash
AUTOBOT_BACKEND_TLS_ENABLED=false      # true: https and wss instead of http and ws
AUTOBOT_BACKEND_TLS_PORT=8443          # Backend port when TLS is on
AUTOBOT_REDIS_TLS_ENABLED=false        # true: rediss instead of redis
```

## 🚀 Common Configuration Scenarios

### Development Setup
```bash
# .env file for development
AUTOBOT_BACKEND_PORT=8001
AUTOBOT_FRONTEND_PORT=5173
AUTOBOT_OLLAMA_HOST=127.0.0.2
AUTOBOT_REDIS_HOST=127.0.0.7
```

### Avoiding Port Conflicts
```bash
# If default ports are in use
export AUTOBOT_BACKEND_PORT=8002
export AUTOBOT_FRONTEND_PORT=3000
export AUTOBOT_REDIS_PORT=6380
./run_agent.sh
```

### Remote Services
```bash
# Ollama on remote server
export AUTOBOT_OLLAMA_HOST=192.168.1.100
export AUTOBOT_OLLAMA_PORT=11434

# Redis on separate machine
export AUTOBOT_REDIS_HOST=192.168.1.200
export AUTOBOT_REDIS_PORT=6379
```

### SSL/HTTPS Production
```bash
# Clients reach the backend over https and wss
export AUTOBOT_BACKEND_TLS_ENABLED=true
export AUTOBOT_BACKEND_TLS_PORT=8443
```

### Docker Deployment
```bash
# The port Redis is published on, on this machine only
export AUTOBOT_REDIS_PORT=6380
docker compose up
```

## 📁 Configuration Files

### Environment Template
Copy `.env.example` to `.env` and customize:
```bash
cp .env.example .env
# Edit .env with your values
```

### Reading a setting in code
Backend code reads the resolved values from the settings object, not from the environment:
```python
from autobot_shared.ssot_config import config

config.backend_url      # scheme, host and port, by the TLS switch
config.port.backend
```

### Frontend Configuration
The frontend reads variables that begin with `VITE_`, for example `VITE_BACKEND_HOST` and
`VITE_BACKEND_PORT`, in `src/config/ssot-config.ts`. Without them it uses the address of the page and the
default ports.

## 🧪 Testing Configuration

Run the configuration validator:
```bash
python autobot-infrastructure/shared/scripts/validate_configuration.py
```

Test specific scenarios:
```bash
# Test custom ports
AUTOBOT_BACKEND_PORT=8002 python autobot-infrastructure/shared/scripts/validate_configuration.py

# Test HTTPS
AUTOBOT_BACKEND_TLS_ENABLED=true python autobot-infrastructure/shared/scripts/validate_configuration.py
```

## 🐳 Docker Integration

In `docker-compose.yml` the environment decides the port Redis is published on; the containers reach each
other on fixed ports:

```yaml
services:
  autobot-redis:
    ports:
      - "127.0.0.1:${AUTOBOT_REDIS_PORT:-6379}:6379"
```

## 🔍 Troubleshooting

### Check Current Configuration
```bash
python -c "from autobot_shared.ssot_config import config; print(f'Backend: {config.backend_url}'); print(f'Ollama: {config.ollama_url}')"
```

### Verify Environment Variables
```bash
env | grep AUTOBOT_
```

### Test Docker Configuration
```bash
docker compose -f docker-compose.yml config
```

### Reset to Defaults
```bash
unset $(env | grep AUTOBOT_ | cut -d= -f1)
```

## 📝 Best Practices

1. **Use .env files** for persistent configuration
2. **Test changes** with the validation script
3. **Document custom setups** for your team
4. **Use meaningful ports** that don't conflict
5. **Secure protocols** in production (HTTPS/WSS)
6. **Backup configurations** before major changes

## 🎯 Advanced Usage

### Multiple Environments
```bash
# development.env
AUTOBOT_BACKEND_TLS_ENABLED=false
AUTOBOT_BACKEND_PORT=8001

# production.env
AUTOBOT_BACKEND_TLS_ENABLED=true
AUTOBOT_BACKEND_TLS_PORT=8443

# Load specific environment
set -a; source production.env; set +a; ./run_agent.sh
```

### Service Discovery Integration
```bash
# Dynamic service discovery
export AUTOBOT_OLLAMA_HOST=$(consul-template -template="{{service \"ollama\"}}")
export AUTOBOT_REDIS_HOST=$(kubectl get service redis -o jsonpath='{.spec.clusterIP}')
```
