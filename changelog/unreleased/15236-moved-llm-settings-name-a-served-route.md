---
type: fix
scope: api
issue: 15236
---
The main server's refused LLM settings writes name the place that really takes the change: the SLM server's LLM settings for provider and configuration, and the embedding switch on the same server for the embedding model. The path they named before was served by nothing.
