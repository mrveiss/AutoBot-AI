---
type: fix
scope: knowledge
issue: 13569
---
The knowledge MCP statistics (`get_knowledge_stats` and `kb://stats`) no longer answer "Internal server error": they report only values the knowledge base has. `chunk_size`, `semantic_chunking_enabled` and `last_update` are dropped because nothing records them, `memory_usage` is now Redis used memory in bytes, and `kb://stats` returns real JSON.
