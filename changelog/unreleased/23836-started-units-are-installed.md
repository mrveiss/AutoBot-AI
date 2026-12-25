---
type: fix
scope: ansible
issue: 23836
---
The full deployment installs the NPU worker, the TTS worker, nginx and Node.js on the nodes that need them. It started both workers and a frontend unit that nothing in it installed, so it stopped on those nodes. The frontend is served by nginx, and its old unit is no longer started.
