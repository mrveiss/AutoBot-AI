---
type: refactor
scope: backend
issue: 22213
---
Four duplicate identity routes are gone: the three role and permission listings under `/api/auth`, and `/api/security/audit-log`. Read the security layer's records with `/api/audit/logs?resource_type=security_layer`; reads of audit entries under `/api/audit` (`logs`, `session/{id}`, `user/{id}`, `failures` and `statistics`) are recorded.
