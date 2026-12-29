---
type: security
scope: knowledge
issue: 21383
---
Knowledge maintenance (orphaned facts, facts of deleted chats, duplicates, clean-up and bulk delete) now files a proposal and removes nothing until a person approves it. Bulk delete, which failed on every call, works again through that approval.
A waiting proposal is never changed, one proposal lists a limited number of entries, only identical copies count as duplicates, and broken metadata is rebuilt from the durable record.
