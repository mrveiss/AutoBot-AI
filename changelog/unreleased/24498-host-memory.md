---
type: fix
scope: ansible
issue: 24498
---
A backend update no longer stops with "Cannot detect host memory" on a machine that has a mount entry Ansible cannot parse, such as WSL with Docker Desktop running. The memory size is read from `/proc/meminfo`. The health check and the disk setup playbook no longer depend on the same facts.
