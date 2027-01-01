---
type: fix
scope: slm
issue: 21873
---
An update now tells the SLM which commit it is deploying: the notification goes to the SLM's own address with the playbooks' service token, and a warning says so when it does not arrive.
