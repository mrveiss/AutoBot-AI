---
type: fix
scope: ansible
issue: 24074
---
The enroll playbooks no longer override what the inventory sets for one host or group: the shared settings come with the inventory, and are loaded by name only when it has none.
