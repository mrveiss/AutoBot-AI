---
type: fix
scope: ci
issue: 24335
---
Commits are faster: finishing a merge checks only the files that differ from both sides, the machine-wide pre-commit lock is gone, and two slow checks do less work for the same result. The shell library self-test and the workflow path filter check now run in CI only.
