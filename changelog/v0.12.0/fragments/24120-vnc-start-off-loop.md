---
type: fix
scope: backend
issue: 24120
---
The backend keeps answering other requests while it starts the VNC server. Starts and restarts still happen one at a time.
