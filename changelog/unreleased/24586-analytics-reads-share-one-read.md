---
type: fix
scope: backend
issue: 24586
---
Codebase Analytics reads its stored findings in the analytics thread pool, so a large read no longer fills the pool that the rest of the backend uses. Requests that ask for the same data while a read runs share that read, unless an indexing run started or ended between them, and a read stops once nobody waits for it. Nothing is cached: the next request reads again. Full reads use larger pages (`AUTOBOT_CHROMA_METADATA_PAGE_SIZE`, now 5000 rows), because the store repeats its filter for every page: a source with about 25,000 findings took 51 pages and ran into the time limit of the problems page, and now takes 6.
