---
type: refactor
scope: backend
issue: 24197
---
Sixteen modules that only forwarded imports are removed; product code and tests import from the module that holds the code. A guard now fails on a new forwarding module.
