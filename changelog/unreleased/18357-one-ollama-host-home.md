---
type: fix
scope: config
issue: 18357
---
The Ollama address clients dial now has one home, `config.ollama_url`. An installation that sets only `OLLAMA_HOST` (bare host, `host:port` or URL) is now honoured by the consumers that read it. `AUTOBOT_OLLAMA_URL`, which was read by nothing, now applies unless it is a shipped loopback default. Order: `AUTOBOT_OLLAMA_ENDPOINT`, `AUTOBOT_OLLAMA_URL`, `AUTOBOT_OLLAMA_HOST`, `OLLAMA_HOST`, loopback. A bind-all value (`0.0.0.0`, `::`) is never dialed, and credentials written in an address are dropped. `vm.ollama` and `port.ollama` describe an Ollama node, so a gateway URL (https or with a path) does not change them. The NPU client's embedding fallback uses the dialed URL under the outbound egress policy.

The overseer agent, the command explanation service, the config manager and the system validator use that address too, and saving the settings no longer stores it as if someone had typed it.

Credentials embedded in a `config.yaml` Ollama endpoint (`user:password@host`) are no longer sent, so a server that needs them will refuse the request.

Not changed here, so these do not follow a gateway URL: chat (`llm_handler.py` and the chat API) and the native deployment check.

Chat trusts every Ollama address the config manager can choose, including the older `local` provider endpoint and `infrastructure.hosts.ollama`, so the outbound policy no longer refuses one of those on a private network.

A host named by `AUTOBOT_OLLAMA_HOST`, in the environment or `.env`, now wins over a remote address left only in the legacy `/api/generate` setting, even when it is `127.0.0.1`. Some installers write that value themselves: an installation that relied on the legacy address must set `AUTOBOT_OLLAMA_HOST` to the remote node or blank it.
