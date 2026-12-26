---
type: fix
scope: security
issue: 18122
---
Pages that the knowledge `crawl_site` tool adds to the knowledge base now belong to the person who asked and are private to them. Before, they were visible to every signed-in user, and crawling a page could overwrite what was already stored for it.
