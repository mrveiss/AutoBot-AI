---
type: fix
scope: ansible
issue: 23858
---
A newly created node certificate names the hosts and addresses it is valid for, so other services can check who they talk to. Certificates that are already on a node are not changed.
