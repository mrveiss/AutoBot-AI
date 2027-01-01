---
type: security
scope: users
issue: 22504
---
SLM sessions, security keys, API keys and single sign-out find an account by the same upper and lower case rule as login. Accounts whose names differ only in case are reported to the identity provider as a conflict, and SLM startup logs such an admin name and continues.
