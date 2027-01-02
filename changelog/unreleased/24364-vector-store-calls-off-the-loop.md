---
type: perf
scope: memory
issue: 24364
---
The Milvus memory provider and several vector store calls do not hold up other requests while they wait for the store, the Milvus setup gives up after a time limit, and the ChromaDB client is built once.
