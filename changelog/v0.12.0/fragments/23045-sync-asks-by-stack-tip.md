---
type: fix
scope: ci
issue: 23045
---
The branch sync asks for a stack's test run by the stack's tip when the run listing does not carry it, waits when a finished run has no conclusion yet, and logs which stack runs it looked at.
