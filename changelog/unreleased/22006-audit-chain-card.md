---
type: feat
scope: frontend
issue: 22006
---
The audit screen now shows administrators whether the audit log's hash chain is intact: when it was last checked, the newest entry, and for a failed check which entries are faulty, with a link to the entry in the event logs. "Verify now" checks the whole chain. If the state cannot be read, the card says so instead of showing the chain as verified.
