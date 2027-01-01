---
type: fix
scope: ansible
issue: 23838
---
Changing the Redis port now reaches the Ansible playbooks, backups, health checks and firewall lists, including the `redis-cli` calls that named no port. Set `AUTOBOT_REDIS_PORT` where Ansible runs (or pass `-e redis_port=N`); the default stays 6379. Runs started by the SLM use its own configured port, including the Redis Stack deployment in the web interface and Redis replication, which used 6379 whatever was configured. Do not set `redis_port` in an inventory any more: `inventory/group_vars/all.yml` is the one place that holds it. A run with `-i inventory.yml` has no such file beside it and needs `-e redis_port=N`.
