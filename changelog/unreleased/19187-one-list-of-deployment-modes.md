---
type: fix
scope: config
issue: 19187
---
The valid values of `AUTOBOT_DEPLOYMENT_MODE` are defined once, in the env registry: `local`, `distributed`, `docker_local` and `kubernetes`. The generated env-var table lists them, and the single-host guide no longer names `hybrid`, `production` or `cloud`. `cloud` was accepted before but selected nothing of its own; it is now ignored with a warning, and AutoBot detects the mode. Where `cloud` was set, use `distributed` when the services run on several machines. An SLM container started outside the supplied Compose file with `cloud` still set, or with the variable removed, is now detected as `docker_local` and stops at startup when `AUTOBOT_DOCKER_MGMT_PREFIX` is unset: set `AUTOBOT_DEPLOYMENT_MODE=distributed` or `SLM_COMPOSE_NODES=false` for it before the update.
