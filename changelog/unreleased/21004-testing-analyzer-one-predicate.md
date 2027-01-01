---
type: refactor
scope: backend
issue: 21004
---
The testing pattern analyzer filters files with the shared exclusion predicate; its custom patterns are now globs, not regular expressions.
