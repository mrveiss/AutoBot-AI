---
type: security
scope: knowledge
issue: 21383
---
Knowledge maintenance (orphaned facts, facts of deleted chats, duplicates, clean-up and bulk delete) now files a proposal and removes nothing until a person approves it. Bulk delete, which failed on every call, works again through that approval.
A waiting proposal is never changed, one proposal lists a limited number of entries, only identical copies count as duplicates, and broken metadata is rebuilt from the durable record.
An approved entry is looked at once more right before it is removed: one that was written since, or that is in use again, stays and is named on the approval. A chat counts as deleted only when neither its file nor an older transcript of it is found.
The same now holds for deleting selected facts, the facts of a collection, or a collection with its facts: the proposal lists each fact as it is, and the approved run removes only those. A fact that changed, is gone or left the collection stays and is named on the approval, one that was added later is not touched, and a collection that still holds a fact stays. Requests for these deletions that were filed before this update do nothing when they are approved; the approval says to ask again.

The knowledge maintenance pages now say that a removal or clean-up was sent for approval and that nothing is removed yet, with a link to the approvals page. A request that already waits, "nothing to remove" and errors each have their own message.
