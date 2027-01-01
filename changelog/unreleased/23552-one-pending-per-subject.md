---
type: fix
scope: approvals
issue: 23552
---
Two requests at the same moment can no longer leave two pending approvals for the same subject. Six more kinds of proposal are now limited to one pending request by the database, and creating a second one answers 409.
