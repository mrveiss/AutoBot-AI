# Environment Variables Reference

AutoBot supports comprehensive configuration through environment variables with the `AUTOBOT_` prefix. All variables have fallback defaults defined in `config/config.yaml`.

## Backend Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_BACKEND_HOST` | `127.0.0.1` | Address clients dial; Ansible writes `backend_advertised_host`, never a bind-all value (#18810) |
| `AUTOBOT_BACKEND_BIND_HOST` | `127.0.0.1` (or `0.0.0.0` on WSL2) | Listen address, from the Ansible `backend_host` variable |
| `AUTOBOT_BACKEND_PORT` | `8001` | Backend server port |
| `AUTOBOT_BACKEND_API_ENDPOINT` | `http://localhost:8001` | Full API endpoint URL |
| `AUTOBOT_BACKEND_TIMEOUT` | `60` | Request timeout in seconds |
| `AUTOBOT_BACKEND_MAX_RETRIES` | `3` | Maximum retry attempts |
| `AUTOBOT_BACKEND_STREAMING` | `false` | Enable streaming responses |
| `AUTOBOT_SHUTDOWN_SETUP_WAIT_SECONDS` | `3.0` | Seconds one shutdown step waits for a shared service still being set up, then closes what is there |

## LLM Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_OLLAMA_HOST` | `http://localhost:11434` | Ollama server endpoint |
| `AUTOBOT_OLLAMA_MODEL` | `qwen3.5:9b` | Default Ollama model (deprecated, use `AUTOBOT_DEFAULT_LLM_MODEL`) |
| `AUTOBOT_OLLAMA_ENDPOINT` | `http://localhost:11434/api/generate` | Ollama API endpoint |
| `AUTOBOT_OLLAMA_SELECTED_MODEL` | `qwen3.5:9b` | Currently selected Ollama model |
| `AUTOBOT_ORCHESTRATOR_LLM` | `llama3.2:1b` | LLM model for orchestrator (Routing tier) |
| `AUTOBOT_DEFAULT_LLM` | `ollama_qwen3.5:9b` | Default LLM identifier |
| `AUTOBOT_TASK_LLM` | `ollama_qwen3.5:9b` | Task-specific LLM identifier |
| `AUTOBOT_LLM_PROVIDER_TYPE` | `local` | LLM provider type (local/cloud) |

### 6-Tier Model Configuration

| Variable | Default | Tier | Purpose |
|----------|---------|------|---------|
| `AUTOBOT_ROUTING_MODEL` | `llama3.2:1b` | Routing | Orchestrator, request routing |
| `AUTOBOT_CLASSIFICATION_MODEL` | `gemma2:2b` | Classification | Intent detection, category assignment |
| `AUTOBOT_LIGHT_PROCESSING_MODEL` | `phi3:mini` | Light Processing | Extraction, formatting |
| `AUTOBOT_VERIFIER_MODEL` | `""` (the light-processing model) | Verifier | Pre-action verifier (own small model; #21844). Fit rule: the dedicated model is used only when the provider is Ollama AND it is already loaded or nothing else is loaded (`/api/ps`). Ollama reports no free VRAM, so a verifier model that is not resident never evicts the chat model: the configured chat model answers instead when it is loaded (else this model is used), with the chat `num_ctx` so the runner is not reloaded (a cold chat reload was measured at 74 s). To keep both resident set `OLLAMA_MAX_LOADED_MODELS` to at least 2 and size VRAM for both. Must be pulled on the Ollama host, else the provider default answers and a startup warning plus a `verifier_model` health degradation say so. |
| `AUTOBOT_INSTRUCTION_MODEL` | `mistral:7b-instruct` | Instruction | RAG, step execution |
| `AUTOBOT_SYSTEM_MODEL` | `dolphin-llama3:8b` | System | Commands, security |
| `AUTOBOT_DEFAULT_LLM_MODEL` | `qwen3.5:9b` | Quality | Chat, research, code |

### LLM Fallback Chain Configuration (GH#8998)

When the primary model hits a rate limit (429) or quota cap, AutoBot automatically routes to backup models. See [LLM Fallback Configuration](../backend/llm-fallback.md) for the full guide.

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_FALLBACK_CHAIN_<MODEL>` | _(none)_ | Comma-separated fallback models for `<MODEL>`. Use `provider:model` format to specify provider (e.g. `anthropic:sonnet,openai:gpt-4o-mini`). Model suffix uses uppercase with underscores (hyphens are auto-converted). |
| `AUTOBOT_FALLBACK_CHAINS` | _(none)_ | JSON object `{"<model>": "<fallback spec>"}` for a primary model whose name has a `.` or `:` (e.g. `{"mistral:7b-instruct": "ollama:llama3.2:1b"}`); same spec format as `AUTOBOT_FALLBACK_CHAIN_<MODEL>`, which cannot spell such names. |

**Examples:**

```bash
# Claude Opus → Sonnet → GPT-4o-mini if Anthropic quota exhausted
AUTOBOT_FALLBACK_CHAIN_OPUS=anthropic:sonnet,openai:gpt-4o-mini

# GPT-4o → mini → local Ollama as last resort
AUTOBOT_FALLBACK_CHAIN_GPT_4O=openai:gpt-4o-mini,ollama:llama3
```

### LLM Rate Limiter Configuration (GH#8170)

Proactive per-provider token-bucket rate limiter (Redis-backed, shared across all uvicorn workers).

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_LLM_RL_<PROVIDER>_RPM` | _(see below)_ | Requests per minute for `<PROVIDER>` (e.g. `AUTOBOT_LLM_RL_ANTHROPIC_RPM=200`) |
| `AUTOBOT_LLM_RL_<PROVIDER>_BURST` | Same as RPM | Burst token capacity for `<PROVIDER>` |

**Provider defaults:** `openai`=500, `anthropic`=60, `groq`=30, `ollama`=600, `vllm`=600, `huggingface`=30, `openrouter`=60, `custom_openai`=120. All others default to 60 RPM.

## Redis Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_REDIS_HOST` | `localhost` | Redis server host |
| `AUTOBOT_REDIS_PORT` | `6379` | Redis server port |

Redis is a required service and has no on/off setting. `AUTOBOT_REDIS_ENABLED` is retired: remove it from `.env`.

## Chat Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_CHAT_MAX_MESSAGES` | `100` | Maximum messages per chat |
| `AUTOBOT_CHAT_WELCOME_MESSAGE` | `Hello! How can I assist you today?` | Default welcome message |
| `AUTOBOT_CHAT_AUTO_SCROLL` | `true` | Auto-scroll chat interface |
| `AUTOBOT_CHAT_RETENTION_DAYS` | `30` | Chat message retention period |

## Knowledge Base Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_KB_ENABLED` | `true` | Enable knowledge base |
| `AUTOBOT_KB_UPDATE_FREQUENCY` | `7` | Update frequency in days |
| `AUTOBOT_KB_DB_PATH` | `` | Knowledge base database path |

## Logging Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_LOG_LEVEL` | `info` | Logging level (debug/info/warning/error) |
| `AUTOBOT_LOG_TO_FILE` | `false` | Enable file logging |
| `AUTOBOT_LOG_FILE_PATH` | `` | Log file path |

## Developer Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_DEVELOPER_MODE` | `false` | Enable developer mode |
| `AUTOBOT_DEBUG_LOGGING` | `false` | Enable debug logging |
| `AUTOBOT_ENHANCED_ERRORS` | `true` | Show enhanced error messages |

## UI Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_UI_THEME` | `light` | UI theme (light/dark) |
| `AUTOBOT_UI_FONT_SIZE` | `medium` | Font size (small/medium/large) |
| `AUTOBOT_UI_LANGUAGE` | `en` | Interface language |
| `AUTOBOT_UI_ANIMATIONS` | `true` | Enable UI animations |

## Message Display Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_SHOW_THOUGHTS` | `true` | Show thought messages |
| `AUTOBOT_SHOW_JSON` | `false` | Show JSON output |
| `AUTOBOT_SHOW_DEBUG` | `false` | Show debug messages |
| `AUTOBOT_SHOW_PLANNING` | `true` | Show planning messages |
| `AUTOBOT_SHOW_UTILITY` | `false` | Show utility messages |

## Security Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_ENABLE_ENCRYPTION` | `false` | Enable data encryption |
| `AUTOBOT_FIELD_ENCRYPTION_KEY` | _(unset)_ | **Legacy, read-only (#17981).** Needed only to read Telegram, WhatsApp, company PM and SSO values sealed before #17981. New values are sealed under a key derived from `AUTOBOT_SECRETS_ROOT_KEY`, bound to where they are stored, and are re-sealed when the product next saves them. **Rotating `AUTOBOT_SECRETS_ROOT_KEY` re-wraps vault grants only**, so field-sealed values stay unreadable until an administrator approves a re-seal (`POST /api/admin/field-seal/reseal-requests`, with `AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS` set), or until they are re-entered. The SLM's SSO provider config is re-sealed by the SLM, not the backend: `POST /api/sso-providers/config-reseal/proposals`, a human approval, then `POST /api/sso-providers/config-reseal/run` with the approval id. Sign-in reads the stored secrets (the SLM vault first), not these config fields (#20744). |
| `AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS` | _(unset)_ | The root key a rotation moves away from (#20744). Set it only while field-sealed values are re-sealed: the backend reads each value under this key and seals it again under `AUTOBOT_SECRETS_ROOT_KEY`. Without it, no re-seal proposal is created (409). The SLM reads the same variable for its SSO provider config re-seal. The builtin updater has no way to set `AUTOBOT_SECRETS_ROOT_KEY_PREVIOUS` on an installed system yet, for the backend or the SLM (#20744). Same format checks as the root key. Remove it only after the approval's recorded outcome shows no failed site (for example while Redis was unavailable); retry the failed sites with a new re-seal request, or re-enter their values, first, because the previous key is what lets the retry read the values that failed. |
| `URLVOID_API_KEY` | _(unset)_ | The APIVoid API key for the domain-reputation check (#23063). The setting keeps its URLVoid name because the provider moved the URLVoid API to APIVoid; save the key on the Secrets page, not in the environment. A call costs one credit per HTTP 200; `AUTOBOT_URLVOID_PLAN` sets the monthly credits. |
| `AUTOBOT_SESSION_TIMEOUT` | `30` | Session timeout in minutes |
| `AUTOBOT_EMBED_ALLOWED_ORIGINS` | `*` | Comma-separated list of allowed origins for embed widget. Use `*` (default) to allow all origins, or specify domains like `https://example.com,https://app.acme.io` to restrict access (GH#9117) |
| `AUTOBOT_EMBED_TRUSTED_PROXIES` | `` | Comma-separated list of trusted proxy IPs for X-Forwarded-For validation. Only connections from these IPs will have their X-Forwarded-For header trusted for rate limiting. Leave empty (default) to rate-limit by direct connection IP only. Example: `10.0.1.100,10.0.1.101` (GH#9117) |

## Voice Interface Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_VOICE_ENABLED` | `false` | Enable voice interface |
| `AUTOBOT_VOICE_RATE` | `1` | Speech rate multiplier |
| `AUTOBOT_VOICE` | `default` | Voice selection |
| `AUTOBOT_VOICE_REALTIME_PROVIDER` | unset | Cloud provider that receives realtime voice audio (`openai`). Unset, unknown or without its key: realtime voice is unavailable. There is no default and no fallback; a stored key alone does not enable it |
| `AUTOBOT_VOICE_REALTIME_MAX_SECONDS` | `1800` | Time limit of one realtime voice call; the server ends the call when it is reached. Zero or less ends a call at once |
| `AUTOBOT_VOICE_REALTIME_CALL_SWEEP_SECONDS` | `5` | How often the server looks for calls that have reached their time limit (1 to 60) |

## Legacy Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTOBOT_USE_LANGCHAIN` | `false` | Use LangChain orchestrator |
| `AUTOBOT_USE_PHI2` | `false` | Use Phi-2 model (deprecated; not provisioned) |

## Frontend Configuration

The frontend uses Vite environment variables with the `VITE_` prefix:

| Variable | Default | Description |
|----------|---------|-------------|
| `VITE_API_BASE_URL` | `http://localhost:8001` | Backend API base URL |

## Usage Examples

### Setting Default LLM Model
```bash
# Quality tier (default for complex tasks)
export AUTOBOT_DEFAULT_LLM_MODEL="qwen3.5:9b"

# Override specific tiers
export AUTOBOT_ROUTING_MODEL="llama3.2:1b"
export AUTOBOT_INSTRUCTION_MODEL="mistral:7b-instruct"
export AUTOBOT_SYSTEM_MODEL="dolphin-llama3:8b"
```

### Using Different Backend Port
```bash
export AUTOBOT_BACKEND_PORT=8002
export AUTOBOT_BACKEND_API_ENDPOINT="http://localhost:8002"
export VITE_API_BASE_URL="http://localhost:8002"
```

### Point at Redis
```bash
export AUTOBOT_REDIS_HOST="redis.example.com"
export AUTOBOT_REDIS_PORT=6380
```

### Developer Mode
```bash
export AUTOBOT_DEVELOPER_MODE=true
export AUTOBOT_DEBUG_LOGGING=true
export AUTOBOT_LOG_LEVEL=debug
```

### Telegram Bot Encryption (GH#9606, #17981)
Bot tokens and webhook secrets are encrypted at rest in Redis with AES-256-GCM,
under a key derived from `AUTOBOT_SECRETS_ROOT_KEY` (provisioned by every install
path). Nothing extra needs to be set. `AUTOBOT_FIELD_ENCRYPTION_KEY` is only needed
to read a token saved before #17981.

## Configuration Priority

Environment variables take precedence over config file values:

1. **Environment Variables** (highest priority)
2. **config/config.yaml** (fallback defaults)
3. **Hardcoded defaults** (last resort, now eliminated)

## Validation

The system validates environment variables on startup and logs applied overrides. Invalid values will fall back to config file defaults with warnings logged.
