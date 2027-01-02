---
type: fix
scope: chat
issue: 24479
---
A chat session id is accepted when it is 1 to 255 letters, digits, `_` and `-`, checked over the whole id. The shared-link routes answer 400 for any other id.
A chat id is checked before it is used.
