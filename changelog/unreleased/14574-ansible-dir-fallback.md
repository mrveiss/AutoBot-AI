---
type: fix
scope: slm
issue: 14574
---
When neither the code checkout nor the installed copy holds an Ansible directory, a playbook run is refused at once and the message names both places it looked. A run from the infrastructure page used to continue with a path that does not exist.
