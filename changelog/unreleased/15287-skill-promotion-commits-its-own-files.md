---
type: fix
scope: backend
issue: 15287
---
Promoting a skill commits in the repository that holds the promoted skill, not in whatever folder the backend happens to run from, and the commit holds that skill's files only.
