---
type: fix
scope: knowledge
issue: 22373
---
A knowledge search that fails is reported as a failed search, not as "no results". Embedding failures are typed as transient or permanent, so the NPU engine's CPU fallback retries the transient ones. The chat model is told the search failed, search routes answer 503, and a knowledge-store outage no longer reads as "fact not found". When only part of a search fails, what the other parts found (keyword matches, documents, temporary knowledge, the web) is still returned and marked as partial; it is an error only when nothing else was found. An unexpected error in the semantic search counts as such a failed part too, instead of emptying the whole result. The multi-source search names each source that failed, documentation and relations included. Keyword results served during such a failure pass the same rejected, expired and not-yet-valid checks as other results, and need a real query word to match. While semantic search is down, keyword results match on the query's own words, allowing for inflected endings. Grouped results follow the same rules as the plain list, and the counts of an answer are those of the results in it.
