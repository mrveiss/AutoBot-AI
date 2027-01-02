---
type: perf
scope: knowledge
issue: 24626
---
The documentation index embeds the pieces of a document together and stores them with one call per batch. The batch size is set with `AUTOBOT_DOC_INDEX_BATCH_SIZE`.
