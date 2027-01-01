---
type: security
scope: backend
issue: 1482
breaking: true
---
The chat recovery route that clears a session's checkpoints looks at the session: a platform admin can clear any session, an organisation admin only one recorded in their own organisation, and everyone else is refused. It reports a failure when the checkpoints could not be cleared. On upgrade: an organisation admin who needs to recover a session with no organisation on record asks a platform admin.
