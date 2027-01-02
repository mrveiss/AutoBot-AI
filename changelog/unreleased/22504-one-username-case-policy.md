---
type: security
scope: users
issue: 22504
---
SLM sessions, security keys, API keys and single sign-out find the account by the username the session names, spelled as stored. Login keeps its own upper and lower case rule. Accounts whose names differ only in case are reported to the identity provider as a conflict, and SLM startup logs such an admin name and continues.
