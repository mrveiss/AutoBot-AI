---
type: fix
scope: backend
issue: 18122
---
Tool calls the chat assistant makes to the built-in MCP tools now send their arguments in the form each tool expects; before, most of them were rejected or ran with no arguments.
