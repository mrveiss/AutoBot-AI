# AUTOBOT_* Environment Variables

> **Tracking:** [#16317](https://github.com/mrveiss/AutoBot-AI/issues/16317),
> [#19674](https://github.com/mrveiss/AutoBot-AI/issues/19674).
> The variable table is generated from the registry at docs build and is not committed.

Every `AUTOBOT_*` environment variable must be registered before code reads it. The pre-commit hook
`env-vars-documented` (`pipeline-scripts/check_env_var_registry.py`) enforces that, and it fails when the
generator cannot render the registry or a table row is committed back into this file. `code-quality.yml` runs the same check over the whole tree.

To add a variable:

1. Add a `register_env_var(EnvVarSpec(...))` call to your component's module,
   `autobot_shared/env_registry_<component>.py`. If the component has none, create one and import it from
   `autobot_shared/env_registry.py` alongside the other `env_registry_*` imports. `env_registry.py` itself
   is at its size ceiling.
2. Stage the registry module. This file needs no edit: the table is built from the registry.

The generated table has no count line, and its rows are sorted by name.

## Env-file family

The tracked env files are templates. The installer and the Ansible roles write the real ones.
[#18555](https://github.com/mrveiss/AutoBot-AI/issues/18555) settled the shape of the family:

| File | Used by |
|---|---|
| `docker/.env.docker` | Docker Compose, through `--env-file docker/.env.docker`. This is the **only** Docker env file. |
| `.env.example` | The full annotated reference for a native install. |
| `.env.base` | The keys every native environment shares, written once. Always loaded first. |
| `.env.localhost`, `.env.native-vm`, `.env.network`, `.env.network-template` | Per-environment overlays on `.env.base`: each holds only what differs. Load the base, then one overlay (`cat .env.base .env.localhost > .env`, or `source` both in that order). |

Host keys use one format in every file:

- A `*_HOST` key is a bare host name or IP address, with no scheme, port or path. Ports go in the matching
  `*_PORT` key. Compose builds `http://${AUTOBOT_OLLAMA_HOST}:11434`, so a URL in a host key breaks it.
- A `*_URL` or `*_ENDPOINT` key carries the scheme, as in `http://`, `redis://` or `ws://`.
- `OLLAMA_HOST` is Ollama's own variable. Its upstream format is `host[:port]`, and it is the only exception.

AutoBot dials the first of these that names a usable address: `AUTOBOT_OLLAMA_ENDPOINT`, `AUTOBOT_OLLAMA_URL`,
`AUTOBOT_OLLAMA_HOST` with `AUTOBOT_OLLAMA_PORT`, then `OLLAMA_HOST` as a legacy input, then loopback.

- An endpoint or URL may omit the scheme; only `http` and `https` are accepted; a trailing `/` or `/api` is removed.
  Without a port, a URL uses its scheme's default (80, 443) and a bare host uses `AUTOBOT_OLLAMA_PORT`.
- **These count as unset:** `http://127.0.0.1:11434`, `http://localhost:11434` and `http://[::1]:11434` (also with
  a trailing `/` or `/api`), because the shipped env files and installers write them. They never beat a configured
  host.
- A port written in `OLLAMA_HOST` wins over a default `AUTOBOT_OLLAMA_PORT`; any other port there wins over it.
- A bind-all value such as `0.0.0.0` is never dialed. Credentials in an address are not supported and are dropped.
- `AUTOBOT_OLLAMA_HOST` is a host: a scheme, port or path written in it is not used.
- In the backend's chat and config manager, a `backend.llm.ollama.endpoint` in `config.yaml` that is not one of the
  unset forms still beats every environment variable above. Next comes the legacy `providers.ollama.endpoint` in the
  `local` section of `backend.llm`, unless it ends in `/api/generate` (the defaults write that form), then the
  variables. When none names an address, the config manager uses `infrastructure.hosts.ollama`, and failing
  that the legacy endpoint that does end in `/api/generate`, without that suffix.
  A `backend.llm.ollama.gpu_endpoint` applies to its `gpu_models`.

The URL is what AutoBot dials. A few readers use the host and `AUTOBOT_OLLAMA_PORT` instead (the node): an endpoint
or URL sets that host only when it is plain `http`, has no path and uses the node's port, and never sets the port.
For a gateway, also set `AUTOBOT_OLLAMA_HOST` if the node is not on this machine.

`repo_tests/env_file_family_18555_test.py` enforces both rules over every tracked env file. It fails when
a host key breaks the format, when two files disagree on a key's format, when a second Docker env file
appears, when an overlay repeats a `.env.base` key with the same value, or when a root `.env.<env>` file
appears outside the known overlays.

<!-- BEGIN_AUTOGEN_ENV_DOCS -->
The table of every registered variable is not committed. It is generated from the registry when the docs
wiki is built (`scripts/ci/build_wiki.py`). To view it locally, run
`python3 pipeline-scripts/generate_env_docs.py` (add `--out FILE` to write it to a file).
<!-- END_AUTOGEN_ENV_DOCS -->

## Remote test node (`AUTOBOT_TEST_NODE_*`, #20935)

- **Host-key trust.** By default the connection uses `StrictHostKeyChecking=accept-new`: the node's key is trusted on
  first use (TOFU) and any later change is refused. The first connection is therefore not authenticated; to pin the
  key, put it in a known_hosts file and set `AUTOBOT_TEST_NODE_KNOWN_HOSTS` to that path. The tool then uses
  `StrictHostKeyChecking=yes` with only that file.
- **Values are validated against the registered ranges.** A non-integer or out-of-range value (for example
  `AUTOBOT_TEST_NODE_SLOTS=0`) is reported or warned about and the default is used.
- **Provisioning prerequisite.** `--provision` installs packages with `sudo -n`, so the SSH user needs passwordless
  sudo for the package manager when the base lacks git, flock, setsid or a Python at the floor. The uv and pip
  versions installed are pinned by `AUTOBOT_TEST_NODE_UV_VERSION` and `AUTOBOT_TEST_NODE_PIP_VERSION`.
- **Fallback.** A missing ssh executable, an SSH timeout or an unreachable node exits 75, and the pre-push hook then
  runs the guards locally; a failing test on the node is a failure, never a fallback.
