---
type: fix
scope: security
issue: 18122
---
Pages stored by a crawl from chat, from an agent tool or from the crawl API belong to the person who asked and are private. Storing pages through the crawl API now needs the same permission as the ordinary add route; crawling without storing stays open to any signed-in user.
