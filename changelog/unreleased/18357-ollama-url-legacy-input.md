---
type: fix
scope: backend
issue: 18357
---
`OLLAMA_URL` is now read by the one Ollama address resolver, as a legacy name ranked after `AUTOBOT_OLLAMA_URL`,
instead of by service discovery. An installation that sets only `OLLAMA_URL` keeps working; one that also sets
`AUTOBOT_OLLAMA_HOST` now dials `OLLAMA_URL`. The deployment check asks Ollama at the address clients dial.
