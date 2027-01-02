---
type: feat
scope: backend
issue: 13421
---
Skill approvals are rows of the one approval record, source `skill_governance`, risk high, and follow its rules
for deciding. Administrators see them in the Approvals inbox and in the SLM Skills tab, and the live notice is the
record's `approval_pending` event. Requests pending in the `skill_approvals` table are copied into the record at
startup, without the start waiting for the copy; that table is kept as it is, and an approval recorded there still
allows promoting its draft. A rejection of the same request, in the record or in that table, means no promotion,
and a request that is already decided in that table takes no other decision.
A request filed for a community hub install promotes no draft.
Skill and autoresearch approvals are approved or rejected; they are not sent back for revision, since nobody
revises them.
