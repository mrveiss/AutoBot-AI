---
type: fix
scope: ansible
issue: 14730
---
Every task of the SLM role and of the shared task files now says itself whether it needs root, so an update that reaches one of them in a new way no longer fails on missing rights. The backup before a database migration can be written whichever way the update runs, and a check now keeps the tags that stop and start the backend the same.
