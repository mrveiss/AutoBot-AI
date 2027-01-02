---
type: fix
scope: ci
issue: 19468
---
Preflight runs pre-commit and gives its output to the two pre-commit checks, which failed on every branch or waited on standard input; a check it cannot run is reported as not run.
