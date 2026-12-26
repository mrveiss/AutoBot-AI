---
type: security
scope: config
issue: 23909
---
Listing, reading and rolling back configuration revisions now need an administrator, as saving the settings does.

A new revision masks credentials at every depth, not only under top-level keys, and a revision stored earlier is masked the same way when it is returned. Rolling back keeps the credential in use where the revision holds a mask.

A change to a credential alone lists no changed key. A rollback cannot bring back an earlier credential from a new revision, and is refused if the text or URL around a hidden value has changed since.

Stored revisions are not rewritten: removing credentials already in them needs the approval queue.
