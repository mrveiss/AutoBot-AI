---
type: fix
scope: backend
issue: 19510
---
A chat-scoped SSH or VNC host added in Secrets can now be looked up from its own chat, and from no other; its VNC password is read in the same scope (#22312). Both delete routes, for a host and for a secret, share one code path.
