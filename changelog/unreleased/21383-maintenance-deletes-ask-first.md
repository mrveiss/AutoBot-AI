---
type: security
scope: knowledge
issue: 21383
---
Knowledge maintenance (orphaned facts, facts of deleted chats, duplicates, clean-up and bulk delete) now files a proposal and removes nothing until a person approves it. Bulk delete, which failed on every call, works again through that approval.
A waiting proposal is never changed, one proposal lists a limited number of entries, only identical copies count as duplicates, and broken metadata is rebuilt from the durable record.
An approved entry is looked at once more right before it is removed: one that was written since, or that is in use again, stays and is named on the approval. A chat counts as deleted only when neither its file nor an older transcript of it is found.
