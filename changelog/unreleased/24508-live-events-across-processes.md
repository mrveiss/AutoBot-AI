---
type: fix
scope: backend
issue: 24508
breaking: false
---
With several backend processes, a live event now reaches the clients of every process, in order for each channel, and so does a workflow notice. A workflow's owner can subscribe to its channel whichever process serves the connection. A client that resumes with its last event number no longer gets an event twice. A process that loses Redis and comes back tells its clients to reload (`resync`). New setting: `AUTOBOT_LIVE_RELAY_RETRY_SECONDS`.
