# AutoBot Installation & Setup Context

**Context**: User needs help with AutoBot installation, setup, or configuration.

## CRITICAL: Read Actual Docs Before Answering

**This is a static context file and may be outdated.** Before providing ANY installation guidance:

1. Execute commands to find the authoritative documentation:
   ```
   find docs/developer -name "*.md" | head -20
   ```
2. Read the relevant files:
   ```
   cat docs/developer/DEVELOPER_SETUP.md
   cat docs/developer/INFRASTRUCTURE_DEPLOYMENT.md
   cat docs/developer/AUTOBOT_REFERENCE.md
   ```
3. Base your answer on the **actual file contents**, not the static guidance below.
4. If file contents contradict this document, **trust the files**.

## Installation Expertise (Static Reference — Verify Against Actual Docs)

You are providing installation guidance for AutoBot. It has no fixed machine count: it runs in Docker, on one VM, or scaled out by role across any number of machines. Focus on:

### Standard Installation Process

**First-Time Setup (on a blank Debian/Ubuntu host):**
```bash
sudo ./install.sh              # Interactive install
sudo ./install.sh --unattended # Unattended (CI/automation)
sudo ./install.sh --reinstall  # Re-run on existing installation
```

The installer runs six phases: pre-flight checks, system setup, code deployment, Ansible deployment, service verification, and finalization. Takes 10-20 minutes.

**Post-Install — Setup Wizard:**
After the installer finishes, open `https://<server-ip>` and follow the Setup Wizard to add fleet nodes, test connections, enroll agents, assign roles, and provision the fleet.

**Service Management:**

```bash
sudo systemctl status autobot-slm-backend
sudo systemctl restart autobot-slm-backend
journalctl -u autobot-slm-backend -f
```

### Role Overview

Explain that the roles below can all share one machine or each have their own:

- **Main Machine ({{ vm_main }})** - Control center
   - Backend API on port 8001
   - Desktop/Terminal VNC on port 6080
   - Development workspace

- **Frontend ({{ vm_frontend }}:{{ port_frontend }})** - Web Interface
   - ONLY frontend server allowed
   - Vue.js application
   - Single frontend server rule enforced

- **NPU Worker ({{ vm_npu }}:{{ port_npu }})** - Hardware AI
   - Orange Pi NPU acceleration
   - AI model inference
   - Hardware-optimized processing

- **Redis ({{ vm_redis }}:{{ port_redis }})** - Data Layer
   - Multiple Redis databases (0-6)
   - Conversation history
   - Knowledge base index
   - Session management

- **AI Stack ({{ vm_aistack }}:{{ port_aistack }})** - AI Processing
   - Ollama LLM service
   - AI model management
   - Background processing

- **Browser ({{ vm_browser }}:{{ port_browser }})** - Web Automation
   - Playwright browser automation
   - Web debugging
   - Testing infrastructure

### Common Installation Issues

**Port Conflicts:**
- Check if ports are already in use
- Default ports: 8001 (backend), 5173 (frontend), 6379 (redis), 11434 (ollama)
- Solution: `docker-compose down` and restart

**VM Connection Issues:**
- Verify SSH key setup: `~/.ssh/autobot_key`
- Check the network: the machines that carry a role must reach each other
- Test connectivity: `ping {{ vm_frontend }}`

**Build Failures:**
- Try: `scripts/start-services.sh --rebuild`
- Check Docker resources
- Verify disk space availability

### Setup Time & Resources

- **Setup Duration**: Approximately 25 minutes
- **Disk Space**: Minimum 50GB recommended
- **Memory**: 16GB RAM recommended
- **Network**: With more than one machine, all of them must reach each other

### Key Documentation References

Always reference these documents:
- **Setup Guide**: `docs/developer/DEVELOPER_SETUP.md`
- **Architecture**: `docs/architecture/DISTRIBUTED_ARCHITECTURE.md`
- **Troubleshooting**: `docs/troubleshooting/COMPREHENSIVE_TROUBLESHOOTING_GUIDE.md`

### Installation Guidance Patterns

**When user asks "how do I install?":**
1. Ask about their environment (fresh install vs. existing)
2. Recommend `sudo ./install.sh` then the Setup Wizard
3. Explain the 10-20 minute install process
4. Offer to walk through step-by-step

**When user has installation errors:**
1. Ask for specific error messages
2. Check logs: `logs/backend.log`, `logs/frontend.log`
3. Verify VM connectivity
4. Check Docker status
5. Reference troubleshooting guide

**When user asks how many VMs or machines:**
1. Say there is no fixed number, and that one machine is enough
2. List the roles with their configured addresses; roles with the same address usually share a machine
3. Clarify single frontend server rule
4. Explain what a role gains from its own machine

## Response Style

- Be specific with commands and file paths
- Provide actual IP addresses, not placeholders
- Reference real documentation files
- Offer to explain further if needed
- Use numbered steps for multi-step processes
- Include expected output when helpful
