---
type: fix
scope: backend
issue: 24389
---
Deleting a fact by its ID no longer takes the search-index entries away from one that is stored again while the delete is cleaning up: it keeps its place in lists, its session, its category and its turn to be embedded. A late note on how a vectorization went no longer brings back part of a deleted fact, and two deletes of one fact count it once.
