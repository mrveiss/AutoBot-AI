---
type: security
scope: backend
issue: 23177
---
An integration secret is used only for the host it was saved for. Existing CI/CD integration secrets are refused until their value names that host in `allowed_host` (a name without a scheme means https); the refusal says so. Cloud secrets need no change.
