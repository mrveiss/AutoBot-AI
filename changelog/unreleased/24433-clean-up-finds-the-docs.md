---
type: fix
scope: knowledge
issue: 24433
---
The daily clean-up no longer removes the whole documentation index: it finds each file below the documentation root, as the indexer names it. It removes nothing when that root cannot be read or when too large a share of entries looks orphaned (AUTOBOT_KNOWLEDGE_ORPHAN_MAX_SHARE, AUTOBOT_KNOWLEDGE_ORPHAN_ALWAYS_REMOVE_FILES). Documentation files whose entries are missing are indexed again at the next start or index run, and search no longer drops ingested web pages as stale.
