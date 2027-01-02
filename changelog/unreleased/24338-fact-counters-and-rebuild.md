---
type: fix
scope: knowledge
issue: 24338
---
The fact counters stay right when a fact is stored again while its old copy is being deleted, and the fact stored again keeps the category of the old copy. Tags and a reverted version are saved in the database and in Redis; a change that is saved while search cannot be updated says so. The routes that read the tags of a fact, search facts by tags and list all tags answer them. A revert leaves who may see the fact as it is, and lists the fact under the tags it then has.

An administrator can add missing lookup entries, lists and vectors of stored facts from the database, and correct the counters, under the knowledge health tools. The report says what cannot be restored, such as which category a fact was in. The rebuild changes no stored text or metadata and deletes no fact, and only one runs at a time. Without a vector store to ask, the vector counters are left as they are and the report says so.

A delete removes the entry from every store, whether it is by ID, in bulk, as a duplicate, as an orphan, by retention or by an approved knowledge wipe. A delete keeps the lookup entries, lists, session, category and pending embedding of a fact that is stored again while it runs (#24389). A duplicate-check entry that another fact holds stays (#24402). Two deletes of one fact count it once, and a delete of an entry that another change holds answers that it is busy.

A clean-up removes only what it can establish: copies of one text that agree on everything a search or a read filters on and on their source, documentation entries whose file is gone from a folder that can be read, and entries that are empty in every store. Duplicate removal keeps the oldest copy. Duplicate and orphan removal list the entries they would remove and run only after exactly those are confirmed. Entries that are held or wait for a person, connector and Claude-memory entries, and entries whose metadata cannot be read, stay. An entry whose text in Redis differs from its stored text stays. The knowledge clean-up restores metadata that cannot be read from the stored entry, and names the entries it cannot restore.

Retention clean-up answers how many entries it would remove and removes them when the request confirms exactly those; entries that retention keeps are not counted. A knowledge wipe states the number of stored entries in its plan, is proposed again where a plan lacks it, and waits while an embedding model switch runs. When a waiting wipe request gets a new plan, a comment says what the plan deletes; the approvals page shows the comments of a request beside its details. The bulk delete route answers.
