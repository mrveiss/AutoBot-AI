---
type: security
scope: backend
issue: 1482
breaking: false
---
The chat recovery route that clears a session's checkpoints looks at the session: a platform admin can clear any session, a damaged one included; an organisation admin only a session whose organisation is currently on record as theirs (the record is kept for 24 hours); everyone else is refused. It reports a failure when the checkpoints could not be cleared.
