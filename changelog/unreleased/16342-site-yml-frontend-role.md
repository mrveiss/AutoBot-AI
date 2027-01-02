---
type: fix
scope: slm
issue: 16342
---
The frontend play of the main deployment playbook (`site.yml`) now names the `frontend` role; it named a role that does not exist. Other plays of that playbook still name missing roles (#20775), so the playbook as a whole does not run yet.
