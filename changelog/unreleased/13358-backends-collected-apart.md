---
type: fix
scope: tests
issue: 13358
---
A pytest run that would collect both backends now stops with a message saying how to run them apart. The remediation script runs each backend's tests in a process of its own and stops when a run gives no result.
