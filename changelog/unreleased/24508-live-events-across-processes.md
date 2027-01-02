---
type: fix
scope: backend
issue: 24508
breaking: false
---
With several backend processes, a live event now reaches the clients of every process, in order for each channel, and so does a workflow notice. A workflow's owner can subscribe to its channel whichever process serves the connection. A client that resumes with its last event number no longer gets the replayed events a second time. When Redis does not answer a publish, the clients of the publishing process still get the event at once. When an event may have been lost (Redis gone or not answering), clients are told to reload (`resync`), and the workflow dashboard and agent heartbeat panel read their state again. New settings: `AUTOBOT_LIVE_RELAY_RETRY_SECONDS`, `AUTOBOT_LIVE_RELAY_RETRY_MAX_SECONDS`, `AUTOBOT_LIVE_RELAY_PING_SECONDS`, `AUTOBOT_LIVE_RELAY_PING_WAIT_SECONDS`.

The workflow automation service now publishes step and end events for its workflows on `workflow:{id}`, so the automation dashboard can follow a run (#24500). The channel of such a workflow is readable by the same people as its status: its owner or an administrator. An error raised after a step finished no longer marks that step failed, and a socket sign-in keeps the token's subject.

The workflow builder now receives the automation service's notices (a step waiting for confirmation, a rejection, a failure, completion, pause, resume, a plan to approve) over its session connection. Only the workflow's owner or an administrator gets them, and a notice carries no command output or error text. (#24505)

A change to a followed file resource now reaches its subscribers, in every backend process, and the resource viewer offers to load the resource again (#24551). Subscribing to a resource's channel takes the same access as reading the resource, and a subscription is ended by its owner, through any process. Files are watched; git and knowledge resources have no change source yet.

A change is reported at least once, by whichever process is watching the file; another takes over if it stops, and watching ends when nobody follows the file any more.

Subscriptions are limited per caller. ---
When live events may have been lost (`resync`), the sprint and kanban boards, the company dashboard, the activity feed, the approvals badge, the open canvas, the provider fallback view and the waiting-CAPTCHA notice read their state again, one read at a time. Notices, the reasoning trace, fallback chips, agent abstention events and the tool approval prompt have nothing stored to read again.

The canvas now loads the server's document and saves changes back to it, and an updated cell shows its text once. The `canvas_cell` event carries `content` (the whole cell) and `owner` instead of `delta`. (#24556)
