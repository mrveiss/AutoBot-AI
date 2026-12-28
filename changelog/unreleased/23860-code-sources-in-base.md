---
type: refactor
scope: backend
issue: 23860
---
The registry of code sources and the check of who may read a source now live in the backend base (code_sources), so knowledge and other features no longer need the codebase analysis package for them. Route addresses, stored data and error messages are unchanged.
