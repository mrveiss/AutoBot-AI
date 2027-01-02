---
type: fix
scope: backend
issue: 22621
---
The backend keeps answering while code is indexed and analysed. The repeated stalls were the code-graph index: for every call it could not resolve directly it read through every node id it knew, on the thread that answers requests. It now looks the name up in an index. It also reads, hashes and parses files and saves its file cache in worker threads, and a file edited while it is being read is picked up by the next run. The cross-language analysis collects files and extracts patterns in a separate process, which stops when the request's time limit passes. A scan uses one anti-pattern detector, with no event loop per file, instead of building both for every file.
