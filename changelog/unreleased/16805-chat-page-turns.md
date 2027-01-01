---
type: fix
scope: chat
issue: 16805
---
In the chat page you can send the next message while a reply is still being written: the server stops that reply,
what had arrived stays, and the new message gets the answer. Pressing Stop now tells you when an action that had
already begun is still finishing.
