---
type: fix
scope: backend
issue: 24472
---
Answering an agent's host selection now takes the id of a stored host and nothing else: address, port and user name are read from the host in Secrets. A host that does not exist or that you cannot use is refused, and so is a host with no user name, which no longer gets a built-in default.
