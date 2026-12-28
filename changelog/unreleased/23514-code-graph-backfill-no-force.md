---
type: fix
scope: code-graph
issue: 23514
---
The startup code-graph backfill no longer forces a full re-embed of every source that lacks a complete build record. It runs unforced, so a source whose last build had a failed file, or was cut short by a restart, re-reads only the failed and changed files. To make that safe the hash-cache version now includes a cache policy (`HASH_CACHE_POLICY` in `services/knowledge/code_index_versioning.py`), so every hash cache written before failed files stopped being cached (#22435) is discarded once: the hash cache is shared, so after deploy every source's next run is one logged full build, and every run after that is incremental. The same one-time build also applies late call resolution (#22985, `EXTRACTOR_VERSION` 3) to graphs indexed before it, so a caller of a function defined in a later file is found by `find_callers` without a forced rebuild. The "Starting background code indexing" log line now names how the run was started (`backfill`, `route` or `post-sync`) next to `force`. Pruning orphaned graph rows of deleted files comes in part 2.
