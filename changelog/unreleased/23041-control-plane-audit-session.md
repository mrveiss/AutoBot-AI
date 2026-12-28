---
type: fix
scope: slm
issue: 23041
---
The admin console now reads and writes the legacy-email and SSO rotation audit entries on the control-plane database, so both operations work and are recorded there. A legacy-email rewrite is recorded as attempted before any user change, and its outcome afterwards.
