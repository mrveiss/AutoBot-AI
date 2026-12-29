---
type: fix
scope: backend
issue: 12358
---
Project path routes stay inside the project and out of source checkouts: the admin file browser and the merge-conflict routes refuse them. Applying a merge resolution needs a supported source file that holds conflict markers.
