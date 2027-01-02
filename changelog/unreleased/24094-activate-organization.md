---
type: feat
scope: user-management
issue: 24094
---
A platform admin can turn a deactivated organization on again, on the Organizations tab of the user administration or with `POST /api/user-management/organizations/{org_id}/activate`. Its teams give access again and its agents can start new runs. Sign-ins that the deactivation ended stay ended. The change is in the audit log.
