---
type: fix
scope: ansible
issue: 23827
---
The full deployment's summary names the node that runs the VNC desktop and the port that was checked, instead of reading a port no inventory defined. The health check tests VNC only on nodes with the `vnc` role. The VNC password is registered through the backend's own host, so a full deployment also registers a desktop on another node, and `deploy.sh --start`, `--stop` and `--restart` handle the VNC server and websockify on every node with the role.
