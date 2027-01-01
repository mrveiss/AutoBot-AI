---
type: fix
scope: chat
issue: 23269
---
Chat replies streamed by the graph now wait when the browser reads slowly, instead of piling up in memory; nothing is dropped, and the message that ends a turn is still delivered at once.
