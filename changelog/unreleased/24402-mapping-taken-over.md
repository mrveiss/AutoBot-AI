---
type: fix
scope: backend
issue: 24402
---
Deleting or updating a fact keeps a duplicate-check entry, by text or by unique key, that another fact has taken over in the meantime, so the same text is not stored a second time afterwards.
