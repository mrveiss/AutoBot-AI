---
type: fix
scope: ansible
issue: 23823
---
The hybrid deployment publishes, opens and checks the ports set in the shared settings. Before, it ignored them and always used the default numbers. The VNC port is now `AUTOBOT_VNC_SERVER_PORT` (default 5901) instead of 5900, and the AI Stack container is given an Ollama address it can reach.
