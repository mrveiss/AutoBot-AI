---
type: security
scope: knowledge
issue: 23753
---
A scraped page is now checked by the content firewall before it is stored in the knowledge base: medium-risk text is stored cleaned, and higher-risk text is not stored. The scrape answer then says `indexed: false` and gives the reason in general words in the `X-Not-Indexed-Reason` header, which the Fetch Page tab shows.
