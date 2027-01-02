---
type: fix
scope: knowledge
issue: 24297
---
The tag list now answers with the tags, filtered by prefix and limit, and the total number that match. A failed read is reported as an error instead of an empty list. Adding, removing and reading one entry's tags now succeed and answer with the entry's tags and the number that changed. Searching by tags now answers with the matching entries, filtered by category and paged, and their total number.
