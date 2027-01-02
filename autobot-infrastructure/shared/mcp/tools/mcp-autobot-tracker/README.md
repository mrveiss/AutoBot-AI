# AutoBot MCP Tracker

An advanced MCP (Model Context Protocol) server that tracks Claude chat conversations, identifies unfinished tasks, correlates errors, and integrates with AutoBot's knowledge base for comprehensive project management.

## 🚀 Features

### 📝 Chat Conversation Tracking
- **Ingest Claude Conversations**: Feed your Claude chat conversations into the tracker
- **Task Extraction**: Automatically identifies TODO items, FIXME comments, and action items
- **Error Detection**: Extracts error messages and exceptions from conversations
- **Context Preservation**: Maintains conversation context across sessions

### 🔍 Background Log Monitoring
- **Real-time Log Analysis**: Monitors AutoBot log files continuously
- **Docker Log Integration**: Tracks all Docker service logs
- **Pattern Recognition**: Identifies recurring error patterns and issues
- **Automatic Categorization**: Organizes errors by component, severity, and type

### 🧠 Knowledge Integration
- **Pattern Analysis**: Analyzes error patterns and generates insights
- **Knowledge Generation**: Creates actionable knowledge entries for AutoBot
- **Error Correlation**: Links related errors and tasks automatically
- **System Insights**: Generates system health and performance insights

### ⚡ Smart Correlations
- **Task-Error Linking**: Uses TF-IDF similarity to correlate tasks with errors
- **Component Mapping**: Maps issues to specific AutoBot components
- **Severity Assessment**: Automatically assesses error severity levels
- **Trend Analysis**: Identifies trends in system behavior

### 🎯 MCP Integration
- **Claude Desktop Compatible**: Works seamlessly with Claude Desktop
- **Resource Access**: Provides easy access to reports and insights
- **Tool Integration**: Rich set of tools for querying and management
- **Real-time Updates**: Live monitoring and reporting

## 📦 Installation

### Prerequisites
- Node.js 18+ with npm
- Redis server (AutoBot's Redis instance, named by `AUTOBOT_REDIS_HOST` and `AUTOBOT_REDIS_PORT`)
- Claude Desktop application
- AutoBot system running

### Quick Install
```bash
# From the tracker directory (the script also works when run from elsewhere)
chmod +x install.sh
./install.sh
```

### Manual Installation
```bash
# Install dependencies
npm install

# Build the project
npm run build

# Create configuration
cp config.example.json config.json

# Configure Claude Desktop (see Configuration section)
```

## ⚙️ Configuration

### Claude Desktop Setup
The installer automatically configures Claude Desktop. Manual configuration:

**Location**: `~/.config/Claude/claude_desktop_config.json` (Linux) or `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS)

```json
{
    "mcpServers": {
        "autobot-tracker": {
            "command": "node",
            "args": ["/path/to/mcp-autobot-tracker/dist/index.js"],
            "env": {
                "AUTOBOT_REDIS_HOST": "<value>",
                "AUTOBOT_REDIS_PORT": "<value>",
                "MCP_TRACKER_REDIS_DB": "<value>",
                "MCP_TRACKER_REDIS_KNOWLEDGE_DB": "<value>",
                "MCP_TRACKER_REDIS_MAIN_DB": "<value>",
                "MCP_TRACKER_REDIS_AUDIT_DB": "<value>",
                "MCP_TRACKER_PROJECT_ROOT": "<value>",
                "MCP_TRACKER_LOG_DIR": "<value>"
            }
        }
    }
}
```

### Environment Variables
**After updating the tracker, run the installer again.** An install made before these settings existed lacks them, so the tracker stops and names the missing one.

- `AUTOBOT_REDIS_PASSWORD`, `AUTOBOT_REDIS_USERNAME` (`REDIS_PASSWORD`, `REDIS_USERNAME` win, as in the platform's client): Redis AUTH. The installers put the password only in `redis.env` (mode 600), which the service reads. They never write it into the unit or the Claude Desktop config: for Claude Desktop, add it to the `env` block yourself and keep that file private.
- `AUTOBOT_REDIS_TLS_ENABLED=true` with `AUTOBOT_REDIS_TLS_PORT`, and `AUTOBOT_TLS_CA_PATH`, `AUTOBOT_TLS_CERT_PATH`, `AUTOBOT_TLS_KEY_PATH` for the certificates. The tracker has no default certificate directory: set the paths.
- `AUTOBOT_REDIS_HOST`, `AUTOBOT_REDIS_PORT`: the Redis endpoint. There is no built-in host; a missing value stops the tracker with a message naming it.
- Service hosts: `AUTOBOT_BACKEND_HOST`, `AUTOBOT_FRONTEND_HOST`, `AUTOBOT_NPU_WORKER_HOST`, `AUTOBOT_AI_STACK_HOST`, `AUTOBOT_BROWSER_SERVICE_HOST`. The old bare names (`MAIN_MACHINE_IP` and the `*_VM_IP` ones) still work for one release.
- `MCP_TRACKER_PROJECT_ROOT`, `MCP_TRACKER_LOG_DIR`: the project root and the directory of the watched logs (`data/logs` under it). `redis-env.sh` sets both; the installer creates the logs there.
- `MCP_TRACKER_REDIS_DB`, `MCP_TRACKER_REDIS_KNOWLEDGE_DB`, `MCP_TRACKER_REDIS_MAIN_DB`, `MCP_TRACKER_REDIS_AUDIT_DB`: database numbers, derived from `redis-databases.yaml`. `install.sh` writes all of these settings; by hand, run `. ./redis-env.sh` in the tracker directory and re-run the installer after a number changes.
- `validate-fixes.cjs` also needs `AUTOBOT_BACKEND_HOST` and `AUTOBOT_BACKEND_TLS_PORT` (`redis-env.sh` sets them too), and accepts a backend certificate from the CA in `AUTOBOT_TLS_CA_PATH`.
- `NODE_ENV`: Environment mode (development/production)

## 🛠️ Usage

### Starting the Service
```bash
# Production mode (systemd service)
./start-mcp-tracker.sh

# Development mode
./dev-run.sh
```

### Management Commands
```bash
./start-mcp-tracker.sh    # Start the service
./stop-mcp-tracker.sh     # Stop the service  
./status-mcp-tracker.sh   # Check service status
./logs-mcp-tracker.sh     # View live logs
./test-mcp-tracker.sh     # Run system tests
```

### Using in Claude Desktop

Once configured, you can use these tools in Claude Desktop:

#### **Ingesting Chat Conversations**
```
Use the "ingest_chat" tool to feed a conversation:
- session_id: unique identifier for the chat
- messages: array of message objects with role, content, timestamp
```

#### **Getting Unfinished Tasks**
```
Use "get_unfinished_tasks" to see all incomplete tasks:
- Optionally filter by session_id
- Shows task description, status, and correlations
```

#### **Analyzing Recent Activity**
```
Use "get_recent_activity" to see what's happening:
- Specify time range (default: last 60 minutes)
- Shows errors, warnings, and new tasks
```

#### **System Health Monitoring**
```
Use "get_system_health" for current system status:
- Service health checks
- Resource usage
- System alerts
```

#### **Knowledge Insights**
```
Use "analyze_and_generate_knowledge" to generate insights:
- Analyzes patterns in errors and tasks
- Creates actionable knowledge entries
- Integrates with AutoBot's knowledge base
```

### Resource Access
The MCP server provides these resources:
- `autobot://unfinished-tasks` - All unfinished tasks
- `autobot://error-correlations` - Errors with correlations  
- `autobot://recent-activity` - Recent monitoring data
- `autobot://system-health` - Current system health
- `autobot://summary-report` - Comprehensive report

## 🗃️ Database Structure

### Redis Database Layout
The names are declared in `redis-databases.yaml`:

- `mcp_tracker`: MCP tracking data (tasks, errors, correlations)
- `knowledge`: generated insights (`mcp_insights:*`, `knowledge:entries`)
- `main`: a short-lived test key written by `validate-fixes.cjs`
- `audit`: read only, to report tracker keys left there by earlier versions; they are moved only by an approved request

### Data Types Stored
- **Tasks**: Extracted from conversations and logs
- **Errors**: Detected errors with severity and component mapping
- **Insights**: Generated knowledge from pattern analysis
- **Health Data**: System health checks and metrics
- **Correlations**: Links between tasks, errors, and insights

## 🔧 Architecture

### Components
1. **Chat Tracker**: Ingests and analyzes conversations
2. **Background Monitor**: Watches logs and Docker containers
3. **Knowledge Integration**: Generates insights and patterns
4. **MCP Server**: Provides tools and resources to Claude

### Data Flow
```
Claude Chats → Task/Error Extraction → Pattern Analysis → Knowledge Generation
     ↓                                        ↑
System Logs → Background Monitor → Redis Storage → MCP Resources
```

### Monitoring Targets
- AutoBot backend logs (`/data/logs/backend.log`)
- Frontend logs (`/data/logs/frontend.log`)
- Redis logs (`/data/logs/redis.log`)
- Docker container logs (all AutoBot services)
- System health metrics

## 🧪 Testing

### Run Tests
```bash
./test-mcp-tracker.sh
```

### Manual Testing
```bash
# Test Redis connection (from the tracker directory; works for either installation, starts nothing)
bash check-redis.sh

# Test service
systemctl status autobot-mcp-tracker.service

# Test in Claude Desktop
# Use any of the MCP tools listed above
```

## 🐛 Troubleshooting

### Common Issues

**Service won't start**
```bash
# Check logs
journalctl -u autobot-mcp-tracker.service -f

# Check Redis connection (from the tracker directory; works for either installation, starts nothing)
bash check-redis.sh
```

**Claude Desktop not seeing MCP server**
- Restart Claude Desktop after configuration changes
- Check config file syntax with `jq . ~/.config/Claude/claude_desktop_config.json`
- Verify file paths in configuration

**No log data being captured**
- Ensure log files exist and are readable
- Check file permissions
- Verify Docker containers are running

**Knowledge insights not generating**
- Ensure sufficient data (3+ errors/tasks for patterns)
- Check Redis DB 1 permissions
- Verify background monitoring is active

### Debug Mode
```bash
export NODE_ENV=development
./dev-run.sh
```

## 📊 Monitoring & Metrics

### Key Metrics Tracked
- **Error Rates**: By component and severity
- **Task Completion**: Success rates and patterns  
- **System Health**: Service uptime and resource usage
- **Knowledge Generation**: Insight creation and confidence scores

### Reports Generated
- **Summary Reports**: Overall system status
- **Pattern Analysis**: Recurring issues and trends
- **Correlation Reports**: Links between errors and tasks
- **Health Reports**: System stability and performance

## 🔐 Security Considerations

- **Redis Access**: Uses read-only access where possible
- **Log Privacy**: Sanitizes sensitive information
- **Process Isolation**: Runs as unprivileged user
- **Resource Limits**: Prevents excessive resource usage

## 🤝 Contributing

This MCP server is designed to evolve with AutoBot. Key extension points:

- **New Log Sources**: Add monitoring for additional log files
- **Enhanced Patterns**: Improve task/error extraction patterns
- **Additional Insights**: Expand knowledge generation algorithms
- **Integration Points**: Add connections to other AutoBot systems

## 📝 License

Part of the AutoBot project. See main project license.

---

## 🎯 Quick Start Example

1. **Install**: Run `./install.sh` from AutoBot directory
2. **Start**: Execute `./start-mcp-tracker.sh`
3. **Test**: Run `./test-mcp-tracker.sh`
4. **Use**: Open Claude Desktop and try:
   - "Get recent activity from AutoBot monitoring"
   - "Show me unfinished tasks"
   - "Analyze patterns and generate knowledge insights"

The MCP tracker will begin monitoring AutoBot immediately and will have useful insights within minutes of operation.

---

## Documentation

- [CLAUDE_DESKTOP_SETUP.md](CLAUDE_DESKTOP_SETUP.md) — Step-by-step Claude Desktop integration guide
- [USAGE_EXAMPLES.md](USAGE_EXAMPLES.md) — Example queries and MCP tool usage
- [PRODUCTION_DEPLOYMENT.md](PRODUCTION_DEPLOYMENT.md) — Production deployment guide
- [IMPLEMENTATION_COMPLETE.md](IMPLEMENTATION_COMPLETE.md) — Implementation record
- [UNFINISHED_TASKS_CORRELATION_REPORT.md](UNFINISHED_TASKS_CORRELATION_REPORT.md) — Task correlation analysis report
