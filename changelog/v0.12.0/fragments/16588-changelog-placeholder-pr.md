---
type: fix
scope: tooling
issue: 16588
---
Compiled release notes no longer link to `/pull/0`: a placeholder `pr:` or `issue:` in a changelog fragment gives no link, and a missing pull request number is read from the merge that brought the fragment to `main`. When that merge bundled several changes, the entry has no pull request link instead of a wrong one.
