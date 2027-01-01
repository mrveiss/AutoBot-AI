---
type: fix
scope: slm
issue: 21873
---
An update that deploys and restarts the SLM now tells it which commit it runs: the notification goes to the SLM's own address with the playbooks' service token, after the deployment, and a warning says so when it does not arrive. The notification route accepts a full commit id and known role names only.
