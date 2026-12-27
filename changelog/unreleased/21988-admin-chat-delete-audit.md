---
type: feat
scope: security
issue: 21988
---
When an administrator deletes another user's chat, the audit log now records it before and after: who did it, which chat, whose it was and which files were removed, never what the chat said. The delete is refused if the first record cannot be written.
