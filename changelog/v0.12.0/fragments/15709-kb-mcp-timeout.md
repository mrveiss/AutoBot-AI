---
type: fix
scope: mcp
issue: 15709
---
The stand-alone knowledge MCP server starts with its default timeout when `AUTOBOT_KB_TIMEOUT` is not a number, and keeps the value between 1 and 300 seconds.
