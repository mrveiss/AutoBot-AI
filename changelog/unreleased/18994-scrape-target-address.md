---
type: fix
scope: slm
issue: 18994
---
After an update, Prometheus no longer scrapes the backend at the address it listens on, which its certificate does not cover. The target, and the address Alertmanager posts to, are now an address the backend is reached at.
The update now also installs Prometheus' alert rules and checks that they are loaded; before, a host that was only updated had none.
