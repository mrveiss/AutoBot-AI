---
type: fix
scope: slm
issue: 23940
---
Deploying a role under a name the role playbook does not know now fails and lists the known names. Before, it reported "Deployed successfully" and deployed nothing.
