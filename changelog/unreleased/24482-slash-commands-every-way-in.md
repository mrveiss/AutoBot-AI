---
type: fix
scope: backend
issue: 24482
breaking: false
---
A slash command sent another way than the chat's own (other chat routes, embed widget, messengers, overseer) is answered with "not available here" instead of being handled as an ordinary message. The compatible APIs refuse `/secrets` only, and mask it in earlier turns. Saved and imported chats keep no `/secrets` value, and the browser keeps the same masked text as the server's history.
