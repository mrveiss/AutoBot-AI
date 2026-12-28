---
type: fix
scope: audit
issue: 22338
---
Conversation-file uploads, creations, copies, deletions and transfers, feature-flag changes and scheduler toggles now record the user's id instead of the username. File quotas are counted as before, and stored rows are unchanged. Removing the access mode of a single endpoint is now recorded too.
