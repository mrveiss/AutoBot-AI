---
type: fix
scope: backend
issue: 21181
---
A knowledge-base collection that sets `synthesis_model`, and the autoresearch meta-agent, now reach the language model with that model. Both passed it under a keyword the LLM service does not take, so the call failed.
