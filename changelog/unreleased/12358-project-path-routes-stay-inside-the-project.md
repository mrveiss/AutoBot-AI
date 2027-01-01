---
type: fix
scope: backend
issue: 12358
breaking: true
---
Project path routes stay inside the project and out of source checkouts: the admin file browser, the merge-conflict, anti-pattern, scan-file and development-speedup routes refuse them, and the architecture scan skips them. Scanning one file for anti-patterns returns its findings instead of an error. Applying a merge resolution needs a file that holds conflict markers. The code-search indexer keeps to the directory it indexes. Resolving and applying a merge conflict refuse secret files, and a file scan that could not finish no longer reports no issues. Checking a finding reads only files of its own checkout. On upgrade: send these routes paths inside the project, and rebuild the code index.
