---
type: fix
scope: slm
issue: 16342
---
The frontend play of the main deployment playbook (`site.yml`) now names the `frontend` role; it named a role that does not exist, so the play could not run.
