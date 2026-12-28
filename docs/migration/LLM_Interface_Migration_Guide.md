# LLM Interface Migration Guide

All inference goes through one service, `LLMService` in
`autobot-backend/services/llm_service.py`. Code that was written against the
older facade interface, removed in #3185, moves to it.

## Architecture

| Part | Where | What it does |
|------|-------|--------------|
| `LLMService` | `services/llm_service.py` | The entry point: task defaults, routing, cache, budget gate, usage records |
| `ProviderRegistry` | `llm_shared/provider_registry.py` | The registered providers, selection order and health checks |
| `BaseProvider` | `llm_shared/base_provider.py` | Base class of the providers in `llm_shared/providers/` |
| `LLMRequest`, `LLMResponse` | `llm_shared/models.py` | The request and reply structures |
| `LLMType`, `ProviderType` | `llm_shared/types.py` | The task types and provider names |

Paths are relative to `autobot-backend/`.

The default providers are registered by `register_default_providers` in
`llm_shared/providers/bootstrap.py`. Ollama is always registered. The others are
registered when their key, URL, project or model is configured.

## Migrating a caller

1. Get the shared service with `get_llm_service()`. Do not build a second one.
2. Call `chat()` for a whole reply, or `stream()` for text chunks.
3. Pass an `LLMType` member as `llm_type`.
4. Read `response.content`, and check `response.error`: `chat()` reports provider
   failures there.

```python
from llm_shared.types import LLMType
from services.llm_service import get_llm_service

service = get_llm_service()
response = await service.chat(messages, llm_type=LLMType.TASK)
if response.error:
    raise RuntimeError(response.error)
text = response.content
```

Streaming raises instead: `RuntimeError` when no provider can serve the request,
and the provider's own exception when a stream fails.

```python
async for chunk in service.stream(messages, llm_type=LLMType.CHAT):
    ...
```

To choose a provider or model, pass `provider_name` or `model_name`. Take the
model from a setting or a constant, never a literal:

```python
from autobot_shared.ssot_hosted_models import hosted_default_model

response = await service.chat(
    messages,
    provider_name="openai",
    model_name=hosted_default_model("openai"),
)
```

For a reply that must match a JSON Schema, use `extract` in
`llm_shared/structured_ops.py`. It validates the reply, retries, and raises
`ExtractionError` when no attempt passes.

## API reference

`LLMService.chat` and `LLMService.stream` take the same arguments, except that
`use_cache` belongs to `chat` only:

```python
async def chat(
    messages,
    *,
    conversation_id=None,
    provider_name=None,
    model_name=None,
    llm_type=None,
    temperature=None,
    max_tokens=None,
    timeout=60,  # stream() has its own default
    use_cache=True,
    **kwargs,  # further LLMRequest fields
) -> LLMResponse
```

| Method | Returns or does |
|--------|-----------------|
| `list_providers()` | Registered providers and whether each is available (async) |
| `list_models(provider_name=None)` | `{provider: [model, ...]}` (async) |
| `get_all_provider_status()` | Availability, active flag and error for each provider (async) |
| `is_provider_healthy(provider_name)` | `(healthy, error)` (async) |
| `get_stats()` | Request and error counts, registry statistics |
| `get_metrics()` | Cache, provider and routing metrics |
| `set_conversation_provider(conversation_id, provider_name)` | Pins a provider for one conversation |
| `clear_conversation_provider(conversation_id)` | Removes the pin |
| `switch_provider(provider, model="", validate=False)` | Moves default requests to a provider until cleared (async) |
| `clear_provider_switch()` | Returns default requests to normal selection (async) |
| `get_active_provider()` | What serves a default request now (async) |

## LLM types

A caller's `temperature` or `max_tokens` wins. Otherwise the type sets them, in
`task_type_defaults` (`services/llm_task_defaults.py`).

| `LLMType` | Default temperature |
|-----------|---------------------|
| `ORCHESTRATOR` | 0.3 |
| `TASK` | 0.5 |
| `CHAT` | `config.llm_temperature` |
| `RAG` | 0.2 |
| `ANALYSIS` | 0.4 |
| `CLASSIFICATION` | 0.1 |
| `EXTRACTION` | 0.1 |
| `GENERAL` (used when none is given) | `config.llm_temperature` |

## Provider selection

A provider switch set with `switch_provider` decides first for requests that
name no provider. It does not apply to a conversation pinned to a provider, or a
run that brought its own provider credentials.

Otherwise `ProviderRegistry.get_provider_for_request` tries, in order:

1. The `provider_name` of the request.
2. The provider pinned to the conversation.
3. The organisation's preference, when the caller passes `org_id` to the registry.
4. The configured order, `AUTOBOT_LLM_PROVIDER_ORDER` (`ollama,*` when unset).
5. Any other registered provider the order permits.

A provider that fails its health check, or whose circuit breaker is open, is
passed over. The choice made in the Settings panel is read by
`resolve_active_llm` (`config/model_config.py`); the selection above does not
call it.

### Fallback on rate limits

When a provider answers with a rate limit or an exhausted quota, the service
tries the model's fallback chain (`llm_shared/fallback_chain.py`). Chains are set
with `AUTOBOT_FALLBACK_CHAINS` or `AUTOBOT_FALLBACK_CHAIN_<MODEL>`. Any other
error is returned to the caller.

## Configuration

Settings are read from the environment through `config`
(`autobot_shared/ssot_config.py`). Provider keys are read from the secrets vault
first. The environment is the fallback for a key the vault does not hold.

| Setting | Meaning |
|---------|---------|
| `AUTOBOT_DEFAULT_LLM_MODEL` | `config.default_llm_model` |
| `AUTOBOT_OLLAMA_ENDPOINT` | Where Ollama is |
| `AUTOBOT_LLM_TEMPERATURE`, `AUTOBOT_LLM_TOP_P` | Sampling defaults |
| `AUTOBOT_LLM_PROVIDER_ORDER` | Fallback order of providers |
| `AUTOBOT_LLM_RESPONSE_CACHE` | Turns the response cache on or off |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` | Register those providers |
| `CUSTOM_OPENAI_BASE_URL` | Registers an OpenAI-compatible endpoint |
| `VLLM_MODEL` | Registers vLLM |

## Errors and monitoring

- Each provider has a circuit breaker, so a failing provider fails fast.
- A rate-limited `chat()` call is retried with backoff.
- Each provider caps its non-streaming requests in flight.
- `chat()` reports a provider's failure in `LLMResponse.error`.
- Token usage is recorded for cost tracking, and a spending limit can refuse a
  request before it is sent.
- `get_stats`, `get_metrics` and `get_all_provider_status` show what is
  happening.

## Adding a provider

Subclass `BaseProvider`, set `provider_name`, and implement
`_chat_completion_impl`, `stream_completion`, `is_available` and `list_models`.
Return errors in `LLMResponse.error`. Register it in
`register_default_providers`. Callers do not change.

## Testing

No test needs a running model. Pick by what the test is about.

### Testing code that calls the service

Give the code a stand-in whose `chat` returns an `LLMResponse`. Functions such as
`extract` take it as `llm_service=`.

```python
from unittest.mock import AsyncMock, MagicMock

from llm_shared.models import LLMResponse
from llm_shared.structured_ops import extract

llm = MagicMock()
llm.chat = AsyncMock(return_value=LLMResponse(content='{"facts": []}'))

result = await extract("Some text", {"type": "object"}, llm_service=llm)
```

For code that calls `get_llm_service()` itself, patch
`services.llm_service.get_llm_service` to return the stand-in. A module that
imported the name at the top must be patched where it uses it.

`MockLLMInterface`, in
`autobot-infrastructure/shared/tests/mock_llm_interface.py`, is a ready stand-in
for fact extraction. Tests in that folder import it directly:

```python
from llm_shared.structured_ops import extract
from mock_llm_interface import MockLLMInterface

schema = {"type": "object", "required": ["facts"]}
result = await extract("AutoBot uses Redis", schema, llm_service=MockLLMInterface())
```

### Testing the service with a mock provider

To run the real routing and task defaults, register a mock provider on a registry
of your own. A service over its own registry also keeps its own provider switch.

```python
from llm_shared.base_provider import BaseProvider
from llm_shared.models import LLMResponse
from llm_shared.provider_registry import ProviderRegistry
from testkit.real_llm_service import load_real_llm_service


class MockProvider(BaseProvider):
    provider_name = "mock"

    async def _chat_completion_impl(self, request):
        return LLMResponse(content="mock reply", provider=self.provider_name)

    async def stream_completion(self, request):
        yield "mock reply"

    async def is_available(self):
        return True

    async def list_models(self):
        return []


registry = ProviderRegistry()
registry.register(MockProvider())
registry.set_fallback_chain(["mock"])

service = load_real_llm_service().LLMService(registry=registry)
response = await service.chat([{"role": "user", "content": "Hello"}], use_cache=False)
assert response.content == "mock reply"
```

The backend `conftest.py` replaces `services.llm_service` with a stub, which is
why the example loads the real one with `load_real_llm_service`. A call through
the service also reaches Redis-backed stores (rate limit, provider health, spend),
so a test must stand in for Redis.

## Troubleshooting

- Read `response.error` and the logs.
- Check the providers with `get_all_provider_status()`.
- If a provider is never chosen, check that it was registered and that
  `AUTOBOT_LLM_PROVIDER_ORDER` does not leave it out.
