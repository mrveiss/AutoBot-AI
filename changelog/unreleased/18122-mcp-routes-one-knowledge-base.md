---
type: fix
scope: knowledge
issue: 18122
---
The knowledge MCP routes now read the one shared knowledge base. They built a second one that nothing initialised, so searches through them could fail. When the knowledge base cannot be initialised they answer 503, and `/mcp/health` reports `unhealthy`.
