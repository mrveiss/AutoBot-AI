---
type: fix
scope: ansible
issue: 24515
---
A node update now installs the system packages that components declare, such as the ones speech input and output need, on backend nodes. Before, only a full provisioning installed them. A package that cannot be installed fails the update before the new backend code is unpacked.
