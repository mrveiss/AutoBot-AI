---
type: perf
scope: backend
issue: 24248
---
Knowledge connectors read and write their notes with the asynchronous Redis client, so a connector run no longer holds up other requests.
