---
type: chore
scope: guards
issue: 16214
---
One helper says which tracked files are shell scripts, the ones without a suffix included, and twelve shell script checks use it. The git-environment and port-fallback hooks also run when such a file changes.
