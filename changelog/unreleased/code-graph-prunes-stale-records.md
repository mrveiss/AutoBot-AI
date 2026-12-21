---
type: fix
scope: knowledge
issue: 23514
---
The code graph no longer grows with every re-index. Re-indexing a file removes that source's node and edge records for the file that the new extraction no longer produces (a renamed function, a removed call), and re-indexing a whole source removes the records of files that left the tree; each prune is logged with node and edge counts. Deleting a code source now also deletes its code-graph records (nodes, edges and provenance), and the count is logged. An unchanged source makes no embed call: the provenance record keeps its stored vector when its document is unchanged, and only its metadata is rewritten. Other sources' records, the legacy unscoped rows (approval-gated cleanup) and the provenance record are never pruned. The new logic is in `services/knowledge/code_graph_prune.py`.
