---
type: fix
scope: ansible
issue: 24049
---

After a change to the service file of the browser, desktop or Redis service, an update now restarts the service with the new file. Before, the change took effect only at the next restart.
