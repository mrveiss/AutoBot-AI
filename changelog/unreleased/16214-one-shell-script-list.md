---
type: chore
scope: guards
issue: 16214
---
One helper says which tracked files are shell scripts, the ones without a suffix included, and the guards that list shell scripts use it. The git-environment and port-fallback hooks also run when such a file changes.
