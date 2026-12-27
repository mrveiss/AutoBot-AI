---
type: fix
scope: slm
issue: 23853
---
The Redis tool on the SLM's Tools page asks the Redis server on the port, and with the password, it is configured with. Before, it always asked port 6379 without a password. The answer names the node it came from, and an answer that arrives after another tool was opened is no longer shown there. The page also shows the reason the server gives when a log or a command fails, instead of only "HTTP 502", shows a shell command that failed or timed out as an error, and a connection test uses the configured SSH user and port when the node has none of its own.
