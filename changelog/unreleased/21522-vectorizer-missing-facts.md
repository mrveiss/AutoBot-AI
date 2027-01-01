---
type: fix
scope: knowledge
issue: 21522
---
The background vectorizer no longer retries fact ids that do not exist on every pass. It keeps colon-bearing fact ids whole, skips the `fact:` key families that are not facts, counts an absent fact as `missing` and takes it out of the pending set, and deleting a fact removes its id from that set.
