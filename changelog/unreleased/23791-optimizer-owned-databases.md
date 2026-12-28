---
type: fix
scope: infrastructure
issue: 23791
---
apply_memory_optimizations changes only AutoBot databases cleared for the shared SQLite settings (conversation files and the transcriber's) and never opens the secrets store or ChromaDB's files. It takes its safety copy with SQLite's online backup under an exclusive lock on a WAL-mode database, checks the copy and the result for integrity, and after a failure restores the original and names the copy.
