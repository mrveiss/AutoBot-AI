---
type: feat
scope: knowledge
issue: 22027
---
The Knowledge health strip shows a quality score and a warnings count. Everyone signed in gets these two figures from `GET /api/knowledge_base/stats`; the other statistics and the list of problems stay with administrators. The fact open in the Browser shows its quality, or "Not assessed". A figure that could not be read is shown as unavailable, and the quality report and health dashboard no longer answer a failed read as a good score. Open knowledge screens also follow an approved wipe, are not told about research-quarantined entries, and an administrator's account is read again before an update is sent.
