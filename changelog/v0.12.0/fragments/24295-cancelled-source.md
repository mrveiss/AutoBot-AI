---
type: fix
scope: backend
issue: 24295
---
A connector source whose work was cancelled counts as failed and is read again, instead of the run ending as a success.
