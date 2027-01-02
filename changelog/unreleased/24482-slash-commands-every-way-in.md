---
type: fix
scope: backend
issue: 24482
breaking: false
---
A slash command sent another way than the chat's own (other chat routes, embed widget, messengers, overseer) is answered with "not available here" instead of being handled as an ordinary message. The compatible APIs refuse `/secrets` only, and mask it in earlier turns. Saved and imported chats keep no `/secrets` value, and the browser keeps the same masked text as the server's history. Goal, task, orchestration and workflow-from-chat routes answer the same way. The chat's assessment commands follow the same rules as their page, the chat routes apply the same check as `/chats/{id}/message` (it follows the configured enforcement mode) and keep the owner of a new chat, and the intelligent agent and orchestration goal routes ask the permission of `/agent/goal`.
A message of only spaces sent to `/api/stream-ai-stack` is answered 400 and starts no chat.
