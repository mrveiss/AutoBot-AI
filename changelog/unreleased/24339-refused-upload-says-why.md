---
type: fix
scope: frontend
issue: 24339
---
A refused upload through the shared client's uploadFile now gives the server's reason, not only the HTTP number. It is sent like any other call that watches its progress, so a rejected session is handled as everywhere else.
