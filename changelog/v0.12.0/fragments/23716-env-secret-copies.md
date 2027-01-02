---
type: security
scope: backend
issue: 23716
---
Administrators can check whether `config.yaml` and `settings.json` hold copies of a secret the environment supplies (`GET /api/settings/env-secret-copies`; file and key names only) and propose removing them. Only keys that the environment setting itself fills are checked. Nothing is removed until an administrator approves the proposal. Each check is audit-logged. The startup check and its configuration summary no longer log the value of a credential setting. A copy is listed only where the environment's value stays in effect once it is removed. Setting a value by name refuses to drop or empty a credential stored in that file, and the settings saves and sync also refuse to empty one that only `config.yaml` holds.

The developer pages show the current settings without their credentials, and an update there logs the names of the changed settings only.

An approved removal changes only the approved keys, also where a hand-edited file shares one block between keys (YAML anchors are written out in full). If the file was written and the reload failed, the audit record says what was removed. A request that meets an open proposal for other copies is refused.
