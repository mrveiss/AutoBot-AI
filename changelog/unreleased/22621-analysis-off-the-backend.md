---
type: fix
scope: backend
issue: 22621
---
The backend keeps answering while code is indexed and analysed. A code-graph run now reads, hashes and parses files off the event loop and finds called names through an index instead of reading every node id for each call; cross-language file collection and pattern extraction run in the code-analysis process; and a scan uses one anti-pattern detector, with no event loop per file, instead of building both for every file.
