---
type: fix
scope: ansible
issue: 23836
---
The full deployment installs the NPU worker, the TTS worker, nginx and Node.js on the nodes that need them. It started both workers and a frontend unit that nothing in it installed, so it stopped on those nodes. The TTS worker is installed and started only on nodes whose `node_roles` name it, as in provisioning; before, it was started on every NPU node. The frontend is served by nginx, and its old unit is no longer started.
