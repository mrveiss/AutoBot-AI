---
type: fix
scope: backend
issue: 20744
---
The database now allows only one pending request to re-seal field values, so two requests made at once cannot both create one. Requests already pending more than once are left as they are, and the upgrade completes.
