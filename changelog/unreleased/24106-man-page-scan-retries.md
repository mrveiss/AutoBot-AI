---
type: fix
scope: knowledge
issue: 24106
---
The scan for changed man pages offers a page until its text and its search vectors are in the knowledge base, and checks the page of every section of a command. A page file without a known section is asked from `man`. A man-page text that a person edited is not overwritten, also when the edit is made during the scan; the scan of a host's changes counts it as kept. A page stored without a record of its ingested text is updated only when nothing ever updated its fact. A run succeeds and says how many pages it stored without search vectors; because of storage it fails only when the knowledge base refuses every page it is given and already holds none of them.
