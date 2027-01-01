---
type: fix
scope: backend
issue: 24390
---
The Notion connector reads the text in toggles, nested lists, columns and tables, in the order of the page, down to `AUTOBOT_NOTION_BLOCK_DEPTH` levels (default 5). A nested block that is not shared with the integration, or is gone, is left out and named in the run's warnings; when a level fails for another reason, the stored text of the page stays. Run a full refresh to read this text for pages that were stored before.
