---
type: fix
scope: security
issue: 22474
---
An administrator's chat can use the admin-only MCP tools again. Each call is checked against the role the account holds at that moment and is recorded with the user. The database, browser and desktop input tools stay closed to chat, the raw data tools keep their limits, and a chat reaches only public addresses with the HTTP client. The tool list the assistant works from now loads, and tool names that differ from their route names are mapped to them.
