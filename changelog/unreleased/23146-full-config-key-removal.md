---
type: feat
scope: backend
issue: 23146
---
`POST /api/settings/config` takes the same `remove` query parameter as `POST /api/settings/backend`: repeatable, dotted key paths that the save removes from `config.yaml`. A save without it removes no key. A path that is not stored, or that holds a stored credential, is refused and nothing is saved.
