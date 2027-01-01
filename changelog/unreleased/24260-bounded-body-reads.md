---
type: fix
scope: backend
issue: 24260
---
An outbound answer that arrives in several pieces is no longer cut after the first one when it is read up to a size limit. robots.txt, sitemaps and third-party reader answers are now read up to a limit (`AUTOBOT_ROBOTS_MAX_BYTES`, `AUTOBOT_SITEMAP_MAX_BYTES` and the existing page limits), and a timeout while reading a body is reported as a failed fetch.
