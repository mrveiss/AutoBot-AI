---
type: fix
scope: chat
issue: 24448
---
When the Redis copy of a chat cannot be written after a saved change, or the save is cancelled, a removal of the older copy is now tried; the cached list of a chat's terminal commands likewise. While Redis is unreachable the removal fails too, and the older copy can be read again afterwards until it expires or is written anew.
