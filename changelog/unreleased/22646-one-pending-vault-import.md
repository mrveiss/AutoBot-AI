---
type: fix
scope: approvals
issue: 22646
---
Two proposals to copy the legacy stored credentials into the vault can no longer be pending at the same time: a second request is answered with the one that is already open.
