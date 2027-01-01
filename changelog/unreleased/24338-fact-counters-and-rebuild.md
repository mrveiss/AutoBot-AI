---
type: fix
scope: knowledge
issue: 24338
---
The fact counters stay right when a fact is stored again while its old copy is being deleted. The fact stored again also keeps the category the old copy was in. Tags, sharing and a reverted version are now saved in the database too, not only in Redis; one that is saved while search could not be updated says so instead of reporting a failure, and adding or removing a tag of one fact no longer answers an error when it worked. Reading the tags of one fact, searching facts by tags and listing all tags work now instead of answering an error, and a revert leaves who may see the fact as it is now. An administrator can add missing lookup entries, lists and vectors of stored facts from the database, and correct the counters, under the knowledge health tools; the report says what cannot be restored, such as which category a fact was in. The rebuild changes no stored text or metadata and deletes no fact. Only one rebuild runs at a time.
