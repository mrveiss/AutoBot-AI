---
type: fix
scope: security
issue: 18122
---
A chat or agent run working for an administrator can no longer file a knowledge wipe proposal in their name. On the raw Redis tools it now has a plain user's limits, and a key scan needs a pattern inside them. The knowledge tools keep the administrator's read-all only for a verified direct sign-in. With authentication disabled, the knowledge MCP routes show the scoped view.
A delete that a person approved still runs from an administrator's chat.

Calling a knowledge or manual-page MCP tool directly over HTTP now needs the same permission the chat assistant already required, so a read-only user can no longer add to or crawl into the knowledge base that way. Adding a document through MCP reports success or failure correctly, and the health check no longer starts the knowledge base.

Storing a page while crawling, scraping or extracting through the web API now needs the knowledge write permission. Fetching without storing stays open to any signed-in user.

Pages stored by a crawl from chat, from an agent tool or from the crawl API belong to the person who asked and are private.

Pages that the knowledge `crawl_site` tool adds to the knowledge base now belong to the person who asked and are private to them. Before, they were visible to every signed-in user, and crawling a page could overwrite what was already stored for it.

An existing fact now answers a new write as a duplicate only if the writer may read it; a system or connector write is answered by a shared fact, or by one with the same owner and visibility. Otherwise the writer's own copy is stored, and no answer names a fact the writer cannot read. A crawl reports how many pages it stored, found already stored, and could not store.
A chat-knowledge context now belongs to the signed-in user who creates it; the request no longer takes a user id.
