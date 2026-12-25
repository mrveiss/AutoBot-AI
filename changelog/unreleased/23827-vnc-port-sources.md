---
type: fix
scope: ansible
issue: 23827
---
The full deployment's summary names the node that runs the VNC desktop and the port that was checked, instead of reading a port no inventory defined. The health check tests VNC only on nodes with the `vnc` role.
