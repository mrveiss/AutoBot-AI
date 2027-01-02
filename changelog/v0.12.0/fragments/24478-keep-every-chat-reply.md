---
type: fix
scope: chat
issue: 24478
---
Saving or loading a chat no longer drops a shorter reply because another turn has a longer one, or a message you sent again on purpose. Only an earlier state of the same reply, or a second save of the same message, is merged away.
