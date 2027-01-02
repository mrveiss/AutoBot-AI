---
type: fix
scope: backend
issue: 24107
---
The count of stored OAuth sign-ins that hold a copy of the app's credentials no longer fails as a whole when one of them cannot be decrypted. That one is counted and named as unreadable.
