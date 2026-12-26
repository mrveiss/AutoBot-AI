---
type: fix
scope: security
issue: 18122
---
Storing a page while crawling, scraping or extracting through the web API now needs the knowledge write permission. Fetching without storing stays open to any signed-in user.
