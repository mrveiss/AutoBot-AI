---
type: change
scope: backend
issue: 13421
---
Skill approvals are rows of the one approval record, source `skill_governance`, risk high: administrators see
them in the Approvals inbox and in the SLM Skills tab, a decided request keeps its first decision and records
who took it, and the live notice is the record's `approval_pending` event. Requests still pending in the
`skill_approvals` table are copied into the record at startup; that table is kept as it is, and an approval
recorded there still allows promoting its draft.
Skill and autoresearch approvals are approved or rejected; they are not sent back for revision, since nobody
revises them.
