---
type: feat
scope: voice
issue: 23314
---
Speech can be recognised by a server that speaks the OpenAI audio API, on the same host, on the network or remote. An administrator gives its address and model id on the SLM page and chooses it there; a key, if the server wants one, is stored on the secrets page. It is never used unless chosen, and nothing takes over when it fails.
