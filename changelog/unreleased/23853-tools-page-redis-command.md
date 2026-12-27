---
type: fix
scope: slm
issue: 23853
---
The Redis tool on the SLM's Tools page asks the Redis server on the port, and with the password, it is configured with. Before, it always asked port 6379 without a password. The page also shows the reason the server gives when a log or a command fails, instead of only "HTTP 502", and a connection test uses the configured SSH user and port when the node has none of its own.
