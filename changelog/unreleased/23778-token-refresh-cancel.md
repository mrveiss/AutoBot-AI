---
type: fix
scope: llm
issue: 23778
---
A cancelled request no longer loses a signed-in provider's rotated token: the refresh and its save finish before the cancellation is raised. After a failed refresh, requests already waiting no longer send the same refresh token again, and a rejected sign-in is flagged before other workers can read it.
