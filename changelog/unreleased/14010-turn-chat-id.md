---
type: security
scope: chat
issue: 14010
---
`POST /api/chat`, `/api/chat/message`, `/api/chat/stream`, `/api/ai-stack` and `/api/stream-ai-stack` check that the caller may use the chat id they send before a turn uses it. A chat the caller may not use is answered 403. An id with no chat yet starts a new chat owned by the caller.
A stored chat with no owner on record answers 404 to everyone but an administrator while ownership checks are on. A chat started through `/api/chats/{chat_id}/message` or `/api/chat/direct` now keeps its owner.
