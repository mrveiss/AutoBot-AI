---
type: fix
scope: backend
issue: 24189
---
A source of a knowledge connector whose reading failed is read again by the next run. For sources that failed before this update, run one full refresh. Nextcloud files that did not change are no longer read in every run, and a Notion page that two connectors share is read by both.
