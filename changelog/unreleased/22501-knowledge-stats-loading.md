---
type: fix
scope: frontend
issue: 22501
---
The knowledge entries table is shown as soon as the entries have loaded. A slow categories or statistics request no longer keeps it on its loading row, and no longer holds an edit or a delete.

When the server cannot read the knowledge base, the Analytics tab of Knowledge Health says so instead of showing counts of 0. The Upload and Manage tabs say when the categories could not be read completely (#22356).
