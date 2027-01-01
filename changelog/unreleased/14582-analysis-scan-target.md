---
type: fix
scope: backend
issue: 14582
---
The code analysis tools scan the directory they are given instead of src/ and backend/, and a run that finds no file now fails instead of reporting clean code.
