---
type: refactor
scope: events
issue: 14894
---
The length of the main event stream and the lifetime of a task's stream can be set with `AUTOBOT_EVENT_STREAM_MAX_LENGTH` and `AUTOBOT_EVENT_STREAM_TASK_TTL_SECONDS`; before, both were fixed in the code.
