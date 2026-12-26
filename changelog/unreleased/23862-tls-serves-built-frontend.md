---
type: fix
scope: ansible
issue: 23862
---
Enabling TLS on a frontend node points the nginx site at the certificate and reloads nginx. It used to install a development server on the port nginx serves the frontend on. The playbook stops one that an earlier run left behind.
