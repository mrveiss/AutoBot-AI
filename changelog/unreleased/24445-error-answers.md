---
type: fix
scope: api
issue: 24445
---
Asking the vectorization status of more than 1000 facts is answered as a bad request instead of a server error, as is a `fact_ids` value that is not a list of strings. A failed reindex no longer reports the error text in its status. A failed hypothesis benchmark no longer puts the error text into its answer.
