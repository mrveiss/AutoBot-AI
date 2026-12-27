---
type: fix
scope: ansible
issue: 24030
---
On a fleet with Redis on its own node, an update no longer points the SLM, the node agents, the backend or the workers at another Redis. It keeps the address each service uses, and the update summary names every service whose address is not the fleet's Redis node. A new service gets the address of the node with the Redis role.
