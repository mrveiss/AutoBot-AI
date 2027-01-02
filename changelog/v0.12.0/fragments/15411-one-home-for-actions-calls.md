---
type: refactor
scope: ci
issue: 15411
---
The CI scripts take every address of GitHub's Actions API from one module, and a test fails when a script builds one itself.
