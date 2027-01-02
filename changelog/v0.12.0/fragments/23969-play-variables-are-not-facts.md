---
type: fix
scope: ansible
issue: 23969
---
The playbooks that provision a host, recover a host, set up service authentication and set up time synchronisation no longer fail on a value that does not exist when they print or save their summary.
