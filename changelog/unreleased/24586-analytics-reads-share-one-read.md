---
type: fix
scope: backend
issue: 24586
---
Codebase Analytics reads its stored findings in the analytics thread pool, so a large read no longer fills the pool that the rest of the backend uses. Requests that ask for the same data while a read runs share that read, and a read stops once nobody waits for it. Nothing is cached: the next request reads again.
