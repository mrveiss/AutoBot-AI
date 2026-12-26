---
type: fix
scope: config
issue: 19187
---
The valid values of `AUTOBOT_DEPLOYMENT_MODE` are defined once, in the env registry: `local`, `distributed`, `docker_local` and `kubernetes`. The generated env-var table lists them, and the single-host guide no longer names `hybrid`, `production` or `cloud`. `cloud` was accepted before but selected nothing of its own; it is now ignored with a warning, and AutoBot detects the mode.
