---
type: refactor
scope: files
issue: 24526
---
The two file managers (`/api/files` and `/api/sandbox/files`) now do their work in one place and follow one rule for delete, rename and new folders, and each of these actions writes one audit record. Deleting a folder with content now needs `recursive=true`: an API client that leaves it out gets a 409. A folder with uncommitted git work, or one git cannot check, needs `force=true` as well, and a root folder cannot be deleted or renamed.
