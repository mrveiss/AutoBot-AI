---
type: fix
scope: slm
issue: 23971
---
Deploying a renewed or rotated certificate from the TLS page puts it on the node, where nginx uses it. The old certificate and key are kept as dated copies and come back if nginx refuses the new pair. If a certificate is not deployed, the answer says why; one that the other nodes would refuse is not deployed at all.
