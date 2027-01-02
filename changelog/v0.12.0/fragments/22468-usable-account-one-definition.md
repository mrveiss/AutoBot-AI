---
type: refactor
scope: security
issue: 22468
---
Whether a user account is usable (active and not deleted) is now defined once, for loaded rows and for database queries. Session refresh in the server manager, secrets vault access and its access report now also treat a deleted account as unusable.
