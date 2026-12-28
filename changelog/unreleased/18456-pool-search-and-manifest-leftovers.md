---
type: fix
scope: backend
issue: 18456
---
The asynchronous SQLite pool hands out its first connection instead of waiting on its own lock. The shared BM25 formula accepts an empty corpus. The browser worker has one package manifest, which also states the Node.js version.
