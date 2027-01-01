---
type: fix
scope: backend
issue: 24508
breaking: false
---
With several backend processes, a live event now reaches the clients of every process, in order for each channel, and so does a workflow notice. A workflow's owner can subscribe to its channel whichever process serves the connection. A client that resumes with its last event number no longer gets the replayed events a second time. When Redis does not answer a publish, the clients of the publishing process still get the event at once. When an event may have been lost (Redis gone or not answering), clients are told to reload (`resync`), and the workflow dashboard and agent heartbeat panel read their state again. New settings: `AUTOBOT_LIVE_RELAY_RETRY_SECONDS`, `AUTOBOT_LIVE_RELAY_RETRY_MAX_SECONDS`, `AUTOBOT_LIVE_RELAY_PING_SECONDS`, `AUTOBOT_LIVE_RELAY_PING_WAIT_SECONDS`.
