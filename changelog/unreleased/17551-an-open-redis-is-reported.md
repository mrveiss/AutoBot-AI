---
type: feat
scope: slm
issue: 17551
---
The SLM's security events show a critical entry while Redis on a node answers other machines without a password. The entry closes by itself once a password is on or Redis no longer listens for other machines. Updates and services are not affected.
