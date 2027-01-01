---
type: refactor
scope: slm-backend
issue: 18610
---
The blue/green role purge playbook is now the tracked file `ansible/playbooks/purge-roles.yml`; the SLM backend runs it and no longer writes `ansible/purge.yml`.
