---
type: fix
scope: knowledge
issue: 24106
---
The scan for changed man pages offers a page again until it is in the knowledge base, and checks the page of every section of a command. A man-page text that a person edited is not overwritten; the scan of a host's changes counts it as kept. A page stored before this change is updated only when nothing ever updated its fact.
