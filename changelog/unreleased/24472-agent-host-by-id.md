---
type: fix
scope: backend
issue: 24472
---
Answering an agent's host selection takes the id of a stored host: address, port and user name are read from that host in Secrets. An id with no host behind it is refused. So is a host with no user name, no address or no SSH capability, with a sentence saying which.
