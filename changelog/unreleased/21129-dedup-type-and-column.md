---
type: fix
scope: analytics
issue: 21129
---
A problems read filtered by type keeps that type, and two unclosed resources on one line are both counted after the next indexing.
