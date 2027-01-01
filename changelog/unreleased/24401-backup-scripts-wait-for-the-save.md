---
type: fix
scope: slm
issue: 24401
---
`utils/backup.sh`, the data migration, the node backup playbook, the access control role, the nightly Redis backup and `deploy-hybrid.sh` now take a Redis dump the same way: a new snapshot made for that run, or the step fails and says why. None of them copies an older file any more. The access control role now copies the Redis data before it changes anything. The data migration can now import, and does so only into a Redis that holds no data (or with `migration_replace_target_data=true`) and that would load the file; otherwise it says why and leaves Redis running. `deploy-hybrid.sh --migrate` no longer reports a migration it did not make: it exports and ends with an error. Dumps and the nightly archive are readable by their owner only. The data migration leaves files that are already at a target, never replaces settings or env files, changes the owner only of what it puts there, and `deploy-full.yml` moves nothing of an old Docker setup unless asked. Copies are named with the time of the run, and no earlier copy is written over.
