---
type: fix
scope: backend
issue: 23908
---
`POST /api/settings/backend` now merges the request into the stored section, so a key the request leaves out stays. Name keys to remove with the `remove` query parameter (repeatable, dotted paths); a path that is not stored is refused. A change that would remove or empty a stored credential is refused, on this route, on the other settings saves and sync, and on rollback.

A save that would replace a stored mapping with a value that is not a mapping is refused unless the key is named in `remove`. Every save of `config.yaml` or `settings.json` by the backend settings code makes the credential check; an approved removal and restoring the previous file after a failed save are the two exceptions. While `config.yaml` exists but cannot be read, settings saves are refused.
