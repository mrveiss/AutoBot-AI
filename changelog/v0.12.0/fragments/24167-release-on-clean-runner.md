---
type: fix
scope: ci
issue: 24167
---
The release job runs on a clean GitHub-hosted machine again, so its changelog commit is no longer refused by a hook left in a reused workspace.
