---
type: fix
scope: knowledge
issue: 18122
---
The knowledge MCP routes now read the one shared knowledge base. They built a second one that nothing initialised, so searches through them could fail. When the knowledge base cannot be initialised they answer 503, and `/mcp/health` reports `unhealthy`.

Five operator scripts with test-like names now use the shared knowledge base instead of building their own, and the construction guard now sees them and the class passed as a factory. The knowledge reindex task fails instead of reporting stats when the knowledge base does not initialise.

Startup no longer reports the knowledge base ready, or starts the system knowledge import, when it failed to initialise. The knowledge inspection scripts no longer start a background data upgrade that their exit would interrupt.

Tool calls the chat assistant makes to the built-in MCP tools now send their arguments in the form each tool expects; before, most of them were rejected or ran with no arguments.
