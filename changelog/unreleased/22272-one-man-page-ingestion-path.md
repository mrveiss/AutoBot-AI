---
type: fixed
scope: knowledge
issue: 22272
---
The man-page scan and changed-pages scan endpoints now write through the one man-page ingestion path, so their facts are keyed per host, linked to the self-model and marked as ingested documents like the others. A page the knowledge base already holds is no longer counted as a storage failure. Pages in a suffixed section (such as `3pm`) keep the key of their man directory, so they are not stored a second time.
