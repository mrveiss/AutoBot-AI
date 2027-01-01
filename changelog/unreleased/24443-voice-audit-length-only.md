---
type: fix
scope: voice
issue: 24443
---
The audit log no longer holds what was said or what was read aloud: the voice routes record the length of the text only, and a failed realtime tool call records the kind of error, not its message. Entries already written are not changed.
