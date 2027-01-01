---
type: fix
scope: slm
issue: 24073
---
Deploying one role to a host that runs several no longer treats the other roles as absent. The deployment now knows which roles the host has, so its clean-up leaves their directories alone, and ChromaDB stays with Redis when the AI stack is deployed beside it. When a host has not reported its roles recently, nothing is cleaned up there. Cancelling a role deployment now also stops the running playbook. A blue-green rollback that cannot put the roles back is reported as failed and leaves them on the other host.
