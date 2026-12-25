---
type: fix
scope: ansible
issue: 23838
---
Changing the Redis port now reaches every playbook, backup, health check and firewall list. Set `AUTOBOT_REDIS_PORT` where Ansible runs (or pass `-e redis_port=N`); the default stays 6379. Runs started by the SLM use its own configured port. A `redis_port` in an inventory file's `all: vars:` block no longer has an effect: `inventory/group_vars/all.yml` is the one place that holds it.
