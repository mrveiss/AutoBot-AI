---
type: security
scope: ansible
issue: 17849
---
Setting up a frontend machine no longer opens the port of the development server to everyone. The production playbooks leave it closed, and the development and container ones open it to the internal network only, so they need `NETWORK_SUBNET`.
