---
type: fix
scope: infra
issue: 23833
---
`redis_memory_limit`, `redis_persistence` and `redis_insight_port` set in an Ansible inventory now take effect; the Redis role overrode them without a message. (On nodes set up by the Redis role, `redis_insight_port` is the port its firewall rule opens.) An update keeps the systemd memory caps in step with the `maxmemory` in the installed Redis config. In `inventory/production.yml` the frontend's served ports are now `nginx_http_port` and `frontend_tls_port`, the names the frontend role reads; the old names `nginx_port`, `nginx_ssl_port` and `vue_build_mode` had no effect on it. Rename them in an inventory of your own.
