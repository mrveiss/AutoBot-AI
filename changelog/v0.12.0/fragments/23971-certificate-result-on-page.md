---
type: fix
scope: slm-frontend
issue: 23971
---
The TLS certificates page no longer reports success when a renewed or rotated certificate did not reach its node. It shows the reason, for a bulk renewal per node, and also the reason when the server refuses to renew. The page waits long enough for a slow machine.
