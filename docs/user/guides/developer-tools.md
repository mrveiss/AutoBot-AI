---
tags:
  - user
  - guides
aliases:
  - Developer Tools
---

# Developer tools

**Analytics > Dev Tools** is for administrators. It holds code templates and the search index status.

## Search index status

Shows what the code search index holds for one registered code source. Nothing is checked when the page opens.

1. Choose a source in **Code source**.
2. Press **Check status**.

The answer is one of:

- **Checking the index...**: the request is running.
- **The status check failed**: with the reason the server gave.
- **No files are indexed for this source.**: the check worked and the index is empty. Index entries expire after 24 hours.
- The number of files indexed, the number of cached searches, and the files per language.

Each answer also says whether NPU acceleration is available.
