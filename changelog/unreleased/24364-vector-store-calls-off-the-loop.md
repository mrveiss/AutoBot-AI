---
type: perf
scope: memory
issue: 24364
---
The Milvus memory provider and several vector store calls no longer hold up other requests while they wait for the store, and the Milvus setup gives up after a time limit.
