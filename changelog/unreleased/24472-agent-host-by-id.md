---
type: fix
scope: backend
issue: 24472
---
Answering an agent's host selection now takes the id of a stored host and nothing else: address, port and user name are read from the host in Secrets. A host that does not exist or that you cannot use is refused. So is a host with no user name (there is no built-in default any more), no address or no SSH capability, with a sentence saying which. The answer carries the host's details for an administrator; otherwise status and id.
