---
type: fix
scope: frontend
issue: 23180
---
The analytics scan runner marks a scan failed when it resolves a failed load, and skipped when the load was aborted. The page's loaders do not hand their outcome to the runner yet.
