---
type: fix
scope: config
issue: 18357
---
The Ollama address now has one home, `config.ollama_url`. An installation that sets only `OLLAMA_HOST` (bare host, `host:port` or URL) is honoured by every consumer; before, most of them dialed loopback. `AUTOBOT_OLLAMA_URL`, which was read by nothing, now applies when it is not a loopback default. Order: `AUTOBOT_OLLAMA_ENDPOINT`, `AUTOBOT_OLLAMA_URL`, `AUTOBOT_OLLAMA_HOST`, `OLLAMA_HOST`, loopback. A bind-all value (`0.0.0.0`, `::`) is never dialed. The NPU client's embedding fallback uses the same URL under the outbound egress policy.
