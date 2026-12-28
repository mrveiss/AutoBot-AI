---
type: fix
scope: ansible
issue: 23807
---
The playbooks that deploy or repair the backend no longer start it on nginx's TLS port, and `update-node.yml` checks the backend on the node itself, so a remote node whose backend listens on loopback only can be marked synced. The restart, symlink and diagnostic playbooks now test the port the backend listens on.
