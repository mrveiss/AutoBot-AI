---
type: fix
scope: backend
issue: 23911
---
`POST /chat/summarize` works again: it reads the conversation's stored messages, the oldest included, and finds them by their identifier.
