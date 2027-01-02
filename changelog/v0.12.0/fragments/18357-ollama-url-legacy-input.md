---
type: fix
scope: backend
issue: 18357
---
`OLLAMA_URL` is now read by the one Ollama address resolver, as a legacy name ranked below `AUTOBOT_OLLAMA_HOST`
and above `OLLAMA_HOST`, instead of by service discovery. An installation that sets only `OLLAMA_URL` keeps
working. Where `OLLAMA_URL` and `OLLAMA_HOST` are both set and no
AutoBot name is, every reader now uses `OLLAMA_URL`. Without a discovery answer the chat now follows the configured host, as every other reader does. The
deployment check asks Ollama at the address clients dial.
