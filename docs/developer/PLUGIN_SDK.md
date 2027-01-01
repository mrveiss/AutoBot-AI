# Plugin SDK Developer Guide
## Building Extensible Plugins for AutoBot

**Issue #730** - Plugin SDK for extensible tool architecture

---

## Overview

The AutoBot Plugin SDK allows you to create modular, self-contained extensions that can be loaded dynamically without modifying core code.

### Key Features

- **Dynamic loading** - Plugins discovered and loaded at runtime
- **Lifecycle management** - Initialize, enable, disable, reload, shutdown
- **Hook system** - Event-based extensibility
- **Type-safe** - Pydantic models and Python type hints
- **Isolation** - Plugins run independently
- **Configuration** - Per-plugin config stored in Redis

---

## Packages: create, test, install

There are three levels of package (see [PLATFORM_MODEL.md](../architecture/PLATFORM_MODEL.md)). All three are one
directory with a `plugin.json`, and one command writes a working one:

```bash
python -m autobot_shared.plugin_sdk.new_package plugin call_counter --into ~/packages
python -m pytest ~/packages/call_counter
```

**What you need installed** to do this outside this repository: Python 3.14, a checkout of AutoBot, and the shared
library from it, `pip install -c constraints/shared.txt -e './autobot_shared[test]'`. No server, database or model.
A `config_schema` in the manifest also needs `jsonschema`.

The command takes one lowercase word as the name, refuses a Python keyword and a name Python or AutoBot already
uses, and never writes into a directory that exists. It writes two tests. The first runs `check_package`, which loads
the package, enables it, runs what it registered through the
[contracts](#public-surface-and-what-a-version-promises), disables and unloads it; a package that registers no hook
and no tool, or a callback that cannot take what its hook passes, fails. The second enables the package with
`enabled_package`, fires its hook and asserts the effect: replace it with a test of what your package does.
**Both run the package's code**, so use them only on code you wrote or have read.

To run it in AutoBot, zip the directory and an administrator installs it (`POST /api/plugins/install/upload`), enables
it and loads it. `entry_point` stays `<name>.main`: `<module>.py` at the top of the package directory. The loader
imports a package only when every module the import would newly run lies in the package's own directory, so an
entry point that leads anywhere else is refused, as is a package whose directory is not known.

### Guide: a plugin

A plugin adds one function at a connection point. The command above writes `main.py`:

```python
"""call_counter: counts the tool calls it sees. Replace this with what your package does."""

from autobot_shared.plugin_sdk.base import BasePlugin
from autobot_shared.plugin_sdk.hooks import Hook, HookRegistry


class CallCounterPackage(BasePlugin):
    """The package's one entry class."""

    calls = 0

    async def initialize(self) -> None:
        HookRegistry().register_hook(Hook.ON_TOOL_CALL.value, self.on_tool_call, plugin_name=self.manifest.name)

    async def on_tool_call(self, tool_name: str, args: dict, session_id: str) -> None:
        self.calls += 1

    async def shutdown(self) -> None:
        HookRegistry().unregister_plugin(self.manifest.name)
```

and `plugin.json`, whose `level` is `plugin` and `extends` is `base`:

```json
{
  "name": "call_counter",
  "version": "0.1.0",
  "display_name": "Call Counter",
  "description": "A new plugin.",
  "author": "unknown",
  "level": "plugin",
  "extends": "base",
  "base_version": "1.2",
  "capabilities": [
    "agent:read"
  ],
  "entry_point": "call_counter.main"
}
```

### Guide: an extension

An extension belongs to one parent package and must name it. It is on only while the parent is.

```bash
python -m autobot_shared.plugin_sdk.new_package extension call_export --extends call_counter --into ~/packages
python -m pytest ~/packages/call_export
```

Its manifest has `"level": "extension"` and `"extends": "call_counter"`. Its test checks the package alone; install
the parent first, or the extension is refused.

### Guide: a module

A module is a large capability that extends only the base.

```bash
python -m autobot_shared.plugin_sdk.new_package module reporting --into ~/packages
python -m pytest ~/packages/reporting
```

**A module outside this repository cannot fill the backend's module connection points yet** (`provides`): those are
read only from packages inside the backend's source tree, and the plugin loader refuses a package that declares them.
An outside module can do what a plugin can. A module never needs the base to import it, and no base feature may
depend on a module or on a local model.

---

## Capabilities: what a package declares and is granted

A package lists in `capabilities` what it needs. A value the base does not know refuses the manifest.

| The package | Needs |
|---|---|
| receives a hook about an agent run, a tool call or a chat message | `agent:read` |
| receives a knowledge-base hook | `kb:read` |
| receives a workflow hook | `workflow:read` |
| receives `on_config_change`, or the credential resolver (only shipped plugins are given one) | `system:env` |
| calls the model service (`LLMService` chat, stream, chat_optimized) | `llm:call` |
| changes what every caller of the model service shares: the provider switch, a conversation's provider, the response cache | `agent:admin` |
| runs a tool it registered | `agent:execute` |
| sends outbound HTTP through the base's client or its guarded fetch, or allows an internal origin | `network:outbound` |
| registers a model provider or a model-call observer | `llm:call` |
| registers a file type | `kb:write` |
| registers an approval handler or review | `agent:admin` |
| registers an HTTP route, or answers a request on it | `network:inbound` |

`HOOK_CAPABILITIES` is the hook table. A shipped plugin is granted what it declares. Any other package is granted
what an administrator approves (`POST /api/plugins/{name}/approve-capabilities`); the approval is kept across
restarts and a plain disable (an off switch), and deleted when the package is unloaded or installed again. It holds
for the declaration it was made against: a package that declares anything else is granted nothing until it is
approved again. An unload answered 404, by a worker that does not hold the package, changes nothing. An unload
whose `shutdown()` raised still removes the package, and with it the approval. Approving and deleting are each
written to the audit trail. A refused use fails for that package only, is logged with its name and appears in
`GET /api/plugins/audit`, which counts uses per package, capability and interval. A worker re-reads approvals when it dispatches a hook or runs a tool (or otherwise asks which packages are
running), so a package that only works in the background keeps a revoked grant in another worker until that worker's
next such dispatch or a restart.

This records and checks a package's declared use. It is not a sandbox and does not contain code running in the process; install only code you trust.

---

## HTTP routes

A package serves HTTP routes without a router. It declares each one in its manifest and fills it in `initialize()`
with a handler; the base serves them all under `/api/packages/{name}/...`. Since SDK 1.2.

```json
"capabilities": ["network:inbound"],
"routes": [{ "method": "GET", "path": "/items/{item}", "access": "user" }]
```

```python
RouteRegistry().register("GET", "/items/{item}", self.item, plugin_name=self.manifest.name)

async def item(self, request: PackageRequest) -> dict:
    return {"item": request.path_params["item"]}
```

- **`access`** is `admin`, `user` (any signed-in user with a role) or an existing permission such as `knowledge.read`.
  Left out, it is `admin`. There is no value that opens a route to someone who is not signed in.
- **`path`** is `/`-separated plain names and `{parameters}`, each a whole segment. Two routes of one method that
  could match the same request refuse the manifest. A trailing slash, an empty, `.` or `..` segment and an encoded
  separator answer 404. Behind the Docker web server an encoded separator is decoded before the backend sees it,
  and the access of the route that then matches applies.
- **The handler** is a coroutine that takes one `PackageRequest`: `method`, `path_params`, `query` (one value per
  name), `body` (parsed JSON of a POST, PUT or PATCH), `user_id` and `role`. It sees no header, cookie or token. It
  returns JSON data; it cannot set a status or a header, stream or open a websocket. It runs as the package.
- **Limits**, each with an `AUTOBOT_PACKAGE_ROUTE_*` setting: the request body limit of every API route, a number of
  requests one package runs at once in a worker (503), a time limit (504) and a number of requests per user per
  minute across all packages (429). There is no response size limit. The time limit interrupts a handler only
  where it awaits: one that blocks the event loop cannot be interrupted and blocks the worker, and one that
  swallows the cancel keeps its slot until it returns or the worker restarts.
- **Answers:** 401 not signed in, 403 without the access, 404 for anything nothing serves (no such route, a package
  that is disabled, not loaded or not granted `network:inbound`), and a fixed 500 when the handler fails; the log
  names the package.
- **Unload** takes no new request, waits for the running ones up to a limit and cancels the rest. A package that
  declares routes is then recorded as disabled, and must be enabled before it can be loaded again. If that cannot
  be confirmed in time, it is still unloaded and the answer says that other workers may still serve it.

**With more than one worker**, a load, an unload and these routes act in the worker that handled them:

- A disable, and the one an unload records, stops the other workers only within the enable-status TTL
  (`AUTOBOT_PLUGIN_ENABLE_CACHE_TTL_S`), and not while the enable table cannot be read.
- A load reaches one worker, so the others answer 404 until they are restarted.
- After the package is enabled again, other workers that never unloaded it may serve the old instance.

The paths are not part of the OpenAPI schema. `hello-plugin` serves `GET /api/packages/hello-plugin/greeting`.

---

## Public surface and what a version promises

These names are public. The list itself is `autobot_shared/plugin_sdk/public_surface.py`; its recorded shape is
`public_surface.json`, and a test fails when the two differ.

| Module | Names |
|--------|-------|
| `autobot_shared.plugin_sdk.base` | `BASE_CONTRACT_VERSION`, `BasePlugin`, `PackageLevel`, `PackageOwns`, `PluginManifest`, `PluginStatus`, `ProvidedPoint`, `RequiredEnvVar` |
| `autobot_shared.plugin_sdk.hooks` | `HOOK_CAPABILITIES`, `HOOK_REGISTRY`, `Hook`, `HookRegistry` |
| `autobot_shared.plugin_sdk.capabilities` | `CapabilityError`, `PluginCapability` |
| `autobot_shared.plugin_sdk.credential_binding` | `CredentialSlot`, `CredentialUnavailableError` |
| `autobot_shared.plugin_sdk.lifecycle` | `report_cleanup_failure` |
| `autobot_shared.plugin_sdk.point_catalog` | `CONTRACTS` |
| `autobot_shared.plugin_sdk.package_check` | `check_package`, `enabled_package` |
| `autobot_shared.file_types_contract` | `FileType` |
| `autobot_shared.tool_sdk.base` | `BaseTool`, `ToolMetadata`, `ToolPermission`, `ToolResult` |
| `autobot_shared.tool_sdk.registry` | `ToolSDKRegistry`, `get_tool_registry` |
| `autobot_shared.logging_manager` | `get_logger` |
| `autobot_shared.http_client` | `get_http_client` |

A class of ours that a public field, parameter or return names is public too: `PluginCapability`, `TrustTier`, and
`HTTPClientManager`, of which only `tracked_request` is promised. Field defaults, declared attributes and class
attribute values are recorded, so changing one is a breaking change.

The connection points and their contract versions (`CONTRACTS`) and the hook payloads (`HOOK_REGISTRY`) are part of
it. Anything not listed may change without notice. Inside AutoBot, `from plugin_sdk.base import BasePlugin` keeps
working; outside it, import from `autobot_shared`.

The SDK version is `base_version`, `MAJOR.MINOR`:

- **Within one major version** nothing public is removed or changed. A new name, or a new optional field or method,
  raises the minor version.
- **A removal** is first listed as deprecated, with what to use instead, in a released minor version, and happens only
  in a new major version. A changed signature also needs a new major version.
- **A base serves** a package written for the same major version and no newer minor, and refuses any other with the
  reason.

*Not yet promised (owner decision):* how long a deprecated name or an old major version is kept. Today only the
current major is served.

---

## Core Components

### BasePlugin

All plugins must inherit from `BasePlugin` and implement:

- `async def initialize()` - Setup resources
- `async def shutdown()` - Cleanup resources

Optional lifecycle methods:

- `async def enable()` - Called when plugin enabled
- `async def disable()` - Called when plugin disabled
- `async def reload()` - Re-initialise state in place (default: shutdown + initialize); changed code needs a restart

### PluginManifest

Pydantic model defining plugin metadata:

```python
{
    "name": "unique-plugin-id",
    "version": "1.0.0",
    "display_name": "Human Readable Name",
    "description": "What this plugin does",
    "author": "Author Name",
    "entry_point": "python.module.path",
    "dependencies": ["other-plugin"],  # Plugin slugs — load order, NOT pip names
    "python_dependencies": ["aiohttp"], # Importable MODULE names (Pillow -> "PIL")
    "config_schema": {...},            # JSON schema
    "hooks": ["hook_name"],            # Hooks provided
    "level": "plugin",                 # "module", "extension" or "plugin" (default)
    "extends": "base",                 # Parent package name, or "base" (default)
    "base_version": "1.2",             # Optional: SDK contract written for, "MAJOR.MINOR"
    "routes": [],                      # Optional: HTTP routes it serves (see "HTTP routes")
    "owns": {                          # Optional; one entry has one enabled owner
        "routes": [], "pages": [], "settings": [],
        "permissions": [], "translations": [], "data_stores": []
    }
}
```

**Level and parent.** A module extends only `"base"`; an extension must name a parent package; a plugin may
extend either. No package may be named `base` or extend itself. `kind` stays `"plugin"` for every level:
`"kind": "extension"` (hook middleware) and `"level": "extension"` (a package under one parent) are different things.

**`owns`.** Entries are compared within one kind, as exact strings after trimming; a blank entry, or one listed twice,
makes the manifest invalid. Two enabled packages that claim one entry are both refused, with what needs them; load
order does not decide. A package that is not enabled, or is refused for another reason, takes no part. Enabling or
loading a package whose entry an enabled package claims answers 409; disable the other one first. An enable is checked
again after it is written, and taken back if another worker enabled a rival meanwhile (both may then be off). When the
enable state cannot be read, a shared claim is not judged: 503, and nothing is switched on.

**`base_version`** is the plugin SDK contract version (currently `1.2`), not the product release. It is supported
when the major is the same and the minor is not newer. Absent means not declared.

**Order and state.** Packages load after their `dependencies` and their parent, and unload in reverse. A package
with a missing requirement, a dependency cycle, an unsupported `base_version` or an invalid manifest is refused:
enable answers 409, and load answers 403 for a package no admin has enabled and otherwise 409. A package is on only
while its parent is: disabling the parent switches its children off and leaves their own settings as they were.

`GET /api/plugins/discover` lists under `refused`, with the reason, every package that is refused and every one held
back because a parent or a dependency is disabled or not loaded, as the worker that answers sees it.

### PluginRegistry

Singleton for managing loaded plugins:

```python
from plugin_sdk.base import PluginRegistry

registry = PluginRegistry()

# Get plugin
plugin = registry.get_plugin("my-plugin")

# List all plugins
all_plugins = registry.get_all_plugins()

# Get enabled plugins
enabled = registry.get_enabled_plugins()
```

---

## Hooks System

Plugins can register callbacks for system events:

### Registering Hooks

```python
from plugin_sdk.hooks import Hook, HookRegistry

class MyPlugin(BasePlugin):
    async def initialize(self):
        hook_registry = HookRegistry()

        # Register for agent execution
        hook_registry.register_hook(
            Hook.ON_AGENT_EXECUTE.value,
            self._on_agent_execute,
            plugin_name=self.manifest.name
        )

    async def _on_agent_execute(self, agent_name: str, **kwargs):
        """Called when agent executes."""
        self._logger.info("Agent executed: %s", agent_name)

    async def shutdown(self):
        # Unregister hooks
        hook_registry = HookRegistry()
        hook_registry.unregister_hook(
            Hook.ON_AGENT_EXECUTE.value,
            plugin_name=self.manifest.name
        )
```

### Available Hooks

| Hook | When Triggered | Arguments |
|------|----------------|-----------|
| `ON_STARTUP` | All plugins loaded | - |
| `ON_SHUTDOWN` | System shutdown | - |
| `ON_CONFIG_CHANGE` | Configuration changes | `key`, `old_value`, `new_value` |
| `ON_AGENT_EXECUTE` | Agent starts execution | `agent_name`, `session_id`, `iteration` |
| `ON_AGENT_COMPLETE` | Agent finishes | `session_id`, `iteration`, `response` |
| `ON_AGENT_ERROR` | Agent error | `session_id`, `iteration`, `error` |
| `ON_TOOL_CALL` | Before each tool call | `tool_name`, `args`, `session_id` |
| `ON_TOOL_COMPLETE` | A turn's tool calls have run | `session_id`, `execution_history` |
| `ON_TOOL_ERROR` | Tool error | `tool_name`, `args`, `error` |
| `ON_MESSAGE_RECEIVED` | Chat message received | `session_id`, `message` |
| `ON_MESSAGE_SENT` | Chat message sent | `session_id`, `message` |
| `ON_KB_SEARCH` | Agentic knowledge-base search | `session_id`, `query`, `context_length` |
| `ON_KB_DOCUMENT_ADDED` | Document added to the KB | `document_id`, `metadata` |
| `ON_KB_DOCUMENT_REMOVED` | Document removed from the KB | `document_id` |
| `ON_WORKFLOW_START` | Workflow begins | `workflow_id`, `context` |
| `ON_WORKFLOW_COMPLETE` | Workflow finishes | `workflow_id`, `result` |
| `ON_WORKFLOW_ERROR` | Workflow error | `workflow_id`, `error` |

The authoritative list is `HOOK_REGISTRY` in `autobot_shared/plugin_sdk/hooks.py`. A subscriber that
requires a parameter not listed there is refused at registration (#20888), and
`repo_tests/hook_dispatch_contract_23162_test.py` fails when a dispatcher sends anything else (#23162).

### Calling Hooks (For Core Code)

```python
from plugin_sdk.hooks import Hook, HookRegistry

hook_registry = HookRegistry()

# Call hook (async)
results = await hook_registry.call_hook(
    Hook.ON_AGENT_EXECUTE.value,
    agent_name="MyAgent",
    params={"foo": "bar"}
)
```

---

## Adding a file type

A file type has a name, extensions, media types, a category and a reader (`FileType` in
`autobot_shared/file_types_contract.py`; connection point `knowledge.file_type`, contract 1.0). Upload, the
connectors, folder watching and extraction ask `file_type_registry` in the backend.

A plugin registers one from `initialize()`:

```python
from file_type_registry import file_types

file_types.register(
    FileType(
        name="rtf",
        extensions=(".rtf",),
        media_types=("application/rtf",),
        category="document",
        read=read_rtf,  # (raw: bytes, filename: str) -> ExtractedDocument
        upload_extensions=(".rtf",),
    )
)
```

**A type added by a plugin exists only in the API server.** Plugins are loaded by the plugin manager, which runs
there and nowhere else: a Celery task, a script or a connector sync in a worker has no reader for it, refuses the
file and says so. A refused file is not ingested and not marked as seen, so a later sync tries it again.

A package inside the backend declares its types in `plugin.json` instead (`provides`, with `target` naming a tuple
of `FileType` and `holds` mapping each name to its extensions); those are read in every process. See
`autobot-backend/file_readers/`.

Size limits, the filename policy, content sniffing, archive checks, HTML sanitising and redaction are the base's
and cannot be changed by a type. A type whose category is `text`, `data` or `markup` is decoded by the base. A
reader that returns page or table structure sets `layout`, which also offers the type to folder watching. An
extension, name or media type that is already declared is refused. A type that was ever claimed stays claimed: once
broken, disabled or removed, its files are refused with the reason and never decoded as plain text. `AUTOBOT_DISABLED_FILE_TYPES` turns types off
by name.

## Configuration

### Plugin Configuration

Plugins receive configuration via `config` parameter:

```python
class MyPlugin(BasePlugin):
    def __init__(self, manifest, config=None):
        super().__init__(manifest, config)
        self.api_key = config.get("api_key") if config else None
        self.timeout = config.get("timeout", 30) if config else 30
```

### Config Schema

Define JSON schema in manifest for validation:

```json
{
  "config_schema": {
    "type": "object",
    "properties": {
      "api_key": {
        "type": "string",
        "description": "API key for external service"
      },
      "timeout": {
        "type": "integer",
        "default": 30,
        "minimum": 1,
        "maximum": 300
      }
    },
    "required": ["api_key"]
  }
}
```

### Updating Config at Runtime

```bash
# Update via API
curl -X PUT http://localhost:8001/api/plugins/my-plugin/config \
  -H "Content-Type: application/json" \
  -d '{"config": {"api_key": "new_key", "timeout": 60}}'
```

Configuration is persisted in Redis at `plugin:config:{plugin_name}`.

---

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/plugins` | GET | List loaded plugins |
| `/api/plugins/discover` | GET | Discover available plugins, whether each is `enabled` (`null`: unknown), and why any is refused or held |
| `/api/plugins/{name}/load` | POST | Load plugin |
| `/api/plugins/{name}/unload` | POST | Unload plugin |
| `/api/plugins/{name}/reload` | POST | Schedule a backend restart so the plugin loads its current code |
| `/api/plugins/{name}/enable` | POST | Enable plugin |
| `/api/plugins/{name}/disable` | POST | Disable plugin |
| `/api/plugins/{name}` | GET | Get plugin info |
| `/api/plugins/{name}/config` | GET | Get plugin config |
| `/api/plugins/{name}/config` | PUT | Update plugin config |
| `/api/packages/{name}/{path}` | as declared | A route the package declares (see "HTTP routes") |

---

## Examples

### Example 1: Hello Plugin (Simple)

See: `plugins/core-plugins/hello-plugin/`

Basic plugin demonstrating lifecycle methods.

### Example 2: Logger Plugin (Hooks)

See: `plugins/core-plugins/logger-plugin/`

Logs system events using hook system.

### Example 3: MCP Wrapper Plugin (Integration)

See: `plugins/core-plugins/mcp-wrapper-plugin/`

Wraps MCP tools for plugin-based access.

---

## Writing a good plugin

See [Best Practices](PLUGIN_PUBLISHING_GUIDE.md#best-practices) and [Offering an MCP Tool Through a Plugin](PLUGIN_PUBLISHING_GUIDE.md#offering-an-mcp-tool-through-a-plugin).

---

## Troubleshooting

### Plugin Not Loading

**Check logs:**
```bash
tail -f /var/log/autobot/backend.log | grep plugin
```

**Common issues:**
- Entry point path incorrect
- Missing dependencies, or a parent that is disabled (see `refused` in `GET /api/plugins/discover`)
- Syntax errors in plugin code
- Invalid manifest JSON

### Plugin Not Discovered

**Check plugin directories:**
```bash
ls -la /opt/autobot/plugins/core-plugins/
```

**Ensure `plugin.json` exists and is valid JSON:**
```bash
cat plugins/my-plugin/plugin.json | jq .
```

### Hooks Not Working

**Verify hook registration:**
```python
from plugin_sdk.hooks import HookRegistry
registry = HookRegistry()
print(registry.get_all_hooks())  # Should list your hooks
```

**Check plugin is enabled:**
```bash
curl http://localhost:8001/api/plugins/my-plugin
# status should be "enabled"
```

---

## Advanced Topics

### Inter-Plugin Communication

Plugins can access each other via registry:

```python
from plugin_sdk.base import PluginRegistry

registry = PluginRegistry()
other_plugin = registry.get_plugin("other-plugin")

if other_plugin and other_plugin.status == PluginStatus.ENABLED:
    result = await other_plugin.some_method()
```

### Custom Hook Types

Define custom hooks in your plugin:

```python
from plugin_sdk.hooks import HookRegistry

# In your plugin
hook_registry = HookRegistry()

# Register custom hook
hook_registry.register_hook(
    "my_plugin:custom_event",
    self._handle_custom_event,
    plugin_name=self.manifest.name
)

# Call custom hook
await hook_registry.call_hook("my_plugin:custom_event", data="foo")
```

### Picking up changed plugin code

A module never executes twice in one process, so a plugin's changed code is not re-imported in place (#22946).
Reloading asks the builtin updater for a backend restart, so every worker loads the plugin once:

```bash
# Make changes to plugin code
vim plugins/my-plugin/main.py

# Schedule the restart; the response is {"status": "accepted", ...}
curl -X POST http://localhost:8001/api/plugins/my-plugin/reload
```

---

## Plugin Directory Structure

```
plugins/
├── core-plugins/              # Built-in plugins (shipped with AutoBot)
│   ├── hello-plugin/
│   │   ├── plugin.json       # Manifest
│   │   └── main.py           # Plugin code
│   ├── logger-plugin/
│   └── mcp-wrapper-plugin/
│
└── community-plugins/         # External/user plugins
    └── my-custom-plugin/
        ├── plugin.json
        ├── main.py
        └── requirements.txt  # Plugin-specific dependencies
```

---

## Security Considerations

### Sandboxing (Future)

Current MVP does not sandbox plugins. Future versions will add:
- Resource limits (CPU, memory)
- Filesystem access restrictions
- Network access controls
- API permission scoping

### Trusted Plugins Only

- Only load plugins from trusted sources
- Review plugin code before loading
- Use plugin signatures (future)

### Configuration Security

- Don't store secrets in `plugin.json`
- Use environment variables or secrets manager
- Encrypt sensitive config in Redis (future)

---

## References

- **Core SDK**: `autobot_shared/plugin_sdk/`
- **Plugin Manager API**: `autobot-backend/plugin_manager.py`
- **Example Plugins**: `plugins/core-plugins/`
- **Issue #730**: Plugin SDK architecture discussion

---

**Document Version:** 1.0
**Last Updated:** 2026-02-16
**Issue:** #730
