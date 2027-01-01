---
type: fix
scope: backend
issue: 19510
---
A chat-scoped SSH or VNC host added in Secrets can now be looked up from its own chat, and from no other; its VNC password is read in the same scope (#22312). Deleting a host through the host list now writes the same audit record as deleting a secret, and deletes nothing when that record cannot be written.
