---
type: fix
scope: backend
issue: 12358
---
Codebase Analytics reads, lists and removes the checkout it keeps for a registered code source only through that source. The source list and the source summaries hold the sources the signed-in administrator may access. A scan of a directory above `data/code-sources` leaves the checkouts in it out; index a registered source by its id.
