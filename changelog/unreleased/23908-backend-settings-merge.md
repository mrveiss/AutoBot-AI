---
type: fix
scope: backend
issue: 23908
---
`POST /api/settings/backend` now merges the request into the stored section, so a key the request leaves out stays. Name keys to remove with the `remove` query parameter (repeatable, dotted paths); a path that is not stored is refused. A change that would remove or empty a stored credential is refused, on this route, on the other settings saves and sync, and on rollback.
