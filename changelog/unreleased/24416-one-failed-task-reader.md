---
type: fix
scope: slm
issue: 24416
---
The provisioning, playbook, TLS and fleet update messages and the update report now name the same failed tasks: ignored and rescued failures are left out, a failed loop counts once, and failed handlers and unreachable hosts are named.
