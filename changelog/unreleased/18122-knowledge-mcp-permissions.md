---
type: fix
scope: security
issue: 18122
---
Calling a knowledge or manual-page MCP tool directly over HTTP now needs the same permission the chat assistant already required, so a read-only user can no longer add to or crawl into the knowledge base that way. Adding a document through MCP reports success or failure correctly, and the health check no longer starts the knowledge base.
