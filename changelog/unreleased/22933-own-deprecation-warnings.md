---
type: fix
scope: backend
issue: 22933
---
The connectors, integrations and web search now send HTTP Basic credentials as a request header, and the web crawler and agent wiki record timezone-aware times. The unused `process_user_request` call of the orchestrator is removed and workflow runs are counted in its status, and other deprecation warnings from our own code and tests are fixed.
