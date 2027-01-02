---
tags:
  - architecture
  - concept
  - positioning
aliases:
  - Platform Model
  - AutoBot Platform Model
  - The AutoBot Stack
  - Core, SLM, and Modules
  - What AutoBot Is
status: current
---

# The AutoBot Platform Model

> **Freshness:** current — 2026-09-14. Structural description of the system as built; classified and location-reviewed under #15192, not re-verified claim-by-claim. Why/How/What and Governance sections added under #16733.

> **Your data. Your AI.**
>
> AutoBot is a self-hosted AI platform you own: a small, solid core, a management
> layer that runs the hard infrastructure for you, and modules you install on top.
> Nothing leaves your machines unless you decide it does.

AutoBot is not a SaaS subscription and not a single application. It is a **platform**:
a stable core that does a few things well, the operational machinery to run private
AI on your own hardware, and named connection points where larger capabilities are
installed as modules. This document is the canonical description of that model — the
mental picture every other doc builds on.

---

## Four levels: base, module, extension, plugin

AutoBot is a small, reusable **base**, and everything else is an installable package on top of it.

| Level | Meaning | Example |
|-------|---------|---------|
| **Base** | Always present, reusable, knows nothing about what sits on top | Chat |
| **Module** | A large capability that extends the base | Company OS |
| **Extension** | A smaller module that belongs to exactly one parent package | Transcriber, under Knowledge |
| **Plugin** | Adds one function at a defined connection point | An image generation provider |

"Extension" means only this level. The in-process classes that hook into the request lifecycle
(subclasses of `Extension` in `autobot-backend/middleware/`, built-ins in `middleware/builtin/`) are
called **hook middleware**. Their manifests still carry the older stored value `"kind": "extension"`, and
the class is still named `Extension`; neither name says which level a package is.

### How a package states its level

One manifest, `plugin.json` (`PluginManifest` in `autobot_shared/plugin_sdk/base.py`), describes all three:
`level` (`module`, `extension` or `plugin`; `plugin` when absent), `extends` (the parent package, or `base`),
`base_version` (the plugin SDK contract it was written for, not the product release) and `owns` (what it declares
as its own; two enabled packages that claim one entry are both refused). A module extends only the base, an
extension names a parent package, a plugin may extend either. A package's `kind` is `"plugin"` whatever its level;
`"kind": "extension"` still means hook middleware, and the loader skips it before the level matters. A parent loads
before its children, and a child is on only while its parent is.

`provides` says which connection points a package fills, and the version of each point's contract it was written
for. A package that only fills points needs no `entry_point`: this loader does not load it, and the points are read
from its manifest by every process, with or without a loader
([#23844](https://github.com/mrveiss/AutoBot-AI/issues/23844)). The points, their contracts and the registry behind
each are in `autobot_shared/plugin_sdk/point_catalog.py`; a contract says what happens when nothing fills its point,
and there is no setting that allows. A package written for a version this base does not serve fills nothing, and
`GET /plugins/discover` gives the reason.

### The dependency rule

**Dependencies point only towards the base. The base never imports a module**, extension or plugin. A
package may import the base. The base reaches a package only through a named **connection point** that the
package fills: it declares what it provides in its own `plugin.json` (`provides`), and the base
asks for the point by name (`autobot-backend/module_connections.py`). With nothing filling a point the
base does without the feature, and a guard refuses: a missing package never means "allowed".
The base does not yet meet this everywhere. `tools/lint/check_layer_boundaries.py` checks static imports
of Company OS, Codebase Analytics and their services only; no other package is checked. The imports that
remain are listed in `repo_tests/layer_boundaries_baseline.txt`, which only shrinks. The check does not see
a module named in a string or looked up at run time, tests, or code outside `autobot-backend/` and
`autobot_shared/`.

### What belongs to the base

- **SLM** (Service Lifecycle Manager). It is installed first and works without Chat or Knowledge.
- **Chat**, including streaming, tool calling and the small agent runner with the agent registry and its
  tool limits.
- **Knowledge base**: retrieval, documents and the knowledge graph.
- **The shared foundation**: login and access control, settings, secrets, storage, events, model access
  (the LLM gateway and provider routing) and the package loader (`autobot_shared/plugin_sdk/`).

### Local inference is optional

Running models on your own hardware is **not** part of the base. An install may use only cloud providers,
and no base feature may require a local model. Local inference is not yet a separate package, so such an
install still carries its libraries; the split is tracked in [#23846](https://github.com/mrveiss/AutoBot-AI/issues/23846).

### Where today's packages sit

This is the level each one belongs to. Where the code does not yet have the boundary, the last column says so.

| Package | Level | Today |
|---------|-------|-------|
| SLM (`autobot-slm-backend/`, `autobot-slm-frontend/`) | Base | Separate service |
| Chat (`autobot-backend/chat_workflow/`, `chat_history/`) | Base | Loads and answers without any module; its shell command tool still needs Company OS ([#23849](https://github.com/mrveiss/AutoBot-AI/issues/23849)) |
| Knowledge (`autobot-backend/knowledge/`) | Base | Loads without any module |
| Foundation (`autobot_shared/`, `user_management/`, `security/`, `llm_shared/`, `events/`) | Base | |
| Company OS (`autobot-backend/llc/`) | Module | `api/`, `services/`, `initialization/` and a few other files still import it ([#23849](https://github.com/mrveiss/AutoBot-AI/issues/23849)) |
| Codebase Analytics (`autobot-backend/api/codebase_analytics/`) | Module | `api/`, `services/`, `initialization/`, `tasks/` and a few other files still import it ([#23860](https://github.com/mrveiss/AutoBot-AI/issues/23860)) |
| Larger workflow features (planners, graph and workflow executors in `orchestration/`) | Module | Not yet split out; the agent registry stays in the base ([#23841](https://github.com/mrveiss/AutoBot-AI/issues/23841)) |
| Transcriber (`autobot-backend/transcriber/`) | Extension of Knowledge | Not yet packaged as one ([#23848](https://github.com/mrveiss/AutoBot-AI/issues/23848)) |
| Packages in `plugins/core-plugins/` | Plugin | `telemetry-prompt-middleware` there describes a hook middleware |

---

## Three Layers

The same platform seen from the operator's side. The bottom two layers together are the base:

```mermaid
graph TB
    subgraph Modules["Modules — installable capabilities"]
        CompanyOS["Company OS<br/>(autonomous agent-company)"]
        Analytics["Codebase Analytics"]
        More["…your modules"]
    end
    subgraph SLM["Management Layer — Service Lifecycle Manager (SLM)"]
        Deploy["Deploy"]
        Operate["Operate"]
        Scale["Scale"]
    end
    subgraph Core["Platform Core — small, solid, yours"]
        Chat["Chat + streaming"]
        KB["Knowledge base<br/>(RAG + knowledge graph)"]
        Gateway["LLM gateway<br/>(provider routing + fallback)"]
        Hooks["Hooks + plugin surface"]
        Gov["Auth, RBAC, governance"]
    end

    Modules --> Core
    SLM -->|deploys and runs| Core
```

### 1. Platform Core — small, solid, yours

The core is deliberately small. It does a handful of things well and changes slowly,
so everything built on top can rely on it:

- **Chat and streaming** — multi-turn conversation with tool/function calling.
- **Knowledge base** — a RAG pipeline over your documents, code, and runbooks,
  backed by a vector store and a **knowledge graph**. This is your platform's
  *institutional memory*: it persists across sessions and is shared by everything
  that runs on the core.
- **LLM gateway** — one place to plug in whichever model you trust, with provider
  routing and automatic fallback when a model hits a rate limit or quota.
- **Local inference (optional)** — where installed, run models on your own hardware (CPU, GPU, or
  NPU) at zero marginal cost per request. A cloud-only install needs no local model.
- **Connection points, hooks and plugins** — where installed packages attach.
- **Auth, RBAC, and governance** — review gates, budgets, and access control that
  every layer above inherits.

The core's promise is the lead identity: **your data stays on your machines, and the
AI stays yours.**

### 2. Management Layer — Service Lifecycle Manager (SLM)

Private AI has a lot of moving infrastructure behind it: a vector database, a cache,
a relational database, an inference server, and background workers — often spread
across more than one machine. The **Service Lifecycle Manager (SLM)** is AutoBot's
management layer for all of it.

> **SLM always means *Service Lifecycle Manager* — AutoBot's management layer.**
> It is never an abbreviation for "small language model." For local model inference,
> see *local inference* in the core layer above.

The SLM owns the full lifecycle of that infrastructure:

| Stage | What the SLM does |
|-------|-------------------|
| **Deploy** | Stands up the stack — vector DB, cache, database, inference, workers — from a blank host or across a fleet, via Ansible. |
| **Operate** | Keeps it running: upgrades, health monitoring, recovery, certificate rotation, and configuration. |
| **Scale** | Grows it: add fleet nodes, add NPU workers, assign roles, and provision new capacity. |

The SLM is what turns "a pile of services" into infrastructure you can actually run
in production without becoming a full-time operator.

### 3. Modules — capabilities installed on the core's bones

Modules are the large capabilities you add on top. A module is not a bolt-on script;
it is built on the platform's bones and **inherits** what the core already provides:

- **Institutional memory** — the RAG knowledge base and knowledge graph, so a module's
  agents start with organizational context instead of a blank slate.
- **Model access** — the same LLM gateway: cloud providers, or models on your own hardware where local
  inference is installed.
- **Hooks** — the same hooks the core exposes.
- **Governance** — review gates, budgets, and RBAC enforced by the core.

Because modules inherit these primitives, they are small relative to what they deliver:
the hard parts (memory, model access, governance, lifecycle) already live in the platform.

Modules that ship with or for AutoBot include:

| Module | What it adds |
|--------|--------------|
| **[Company OS](../llc/_index.md)** | An autonomous *agent-company* — agents, goals, backlog, heartbeat scheduling, and board governance |
| **Codebase Analytics** | Code structure analysis, risk detection, and dependency insights — all on your own hardware |

The Transcriber (general-purpose audio transcription: projects, recordings, local transcription, and export) is
not a module but an extension of the Knowledge base.

See the [Capability Catalog](../features/CATALOG.md) for the full picture of what each
module and the core provide.

---

## The Flagship Module: Company OS

**Company OS** is the reference module — an autonomous *agent-company* you install on
AutoBot. It lets you define a company of AI agents (and human co-workers), give them
goals and a backlog, schedule them to work autonomously, and govern their spend.

Company OS is a clean illustration of the module model because it is almost entirely composed
of inherited platform primitives:

| Company OS needs… | …inherited from the platform core |
|------------|-----------------------------------|
| Agents that remember across runs | Knowledge base + knowledge graph (institutional memory) |
| Affordable 24/7 autonomous execution | The LLM gateway, with local inference where installed |
| Wiring agents into scheduled work | Hooks |
| Budget caps and approval gates | Governance (RBAC, review gates, budgets) |

See **[Company OS](../llc/_index.md)** for the module overview and the
[Company OS PRD](../planning/PRD_AutoBot_LLC_Module.md) for the full specification.

---

## Why this model

- **Stability where it matters.** A small core that changes slowly lets modules and
  fleets depend on it without churn.
- **Operability.** The SLM means private AI is something you can deploy and *keep
  running*, not just stand up once.
- **Leverage.** Modules deliver large outcomes with little code because the platform
  already carries memory, model access, and governance.
- **Ownership, end to end.** Core, management layer, and modules all run on
  infrastructure you control. Your data. Your AI.

## Why, How, What

- **Why.** Private AI you trust with your business knowledge shouldn't require handing
  that knowledge — or control of the intelligence itself — to someone else's server.
  AutoBot exists so private AI can be owned like infrastructure, not rented like a
  subscription.
- **How.** By keeping what must stay stable separate from what gets built on top: the
  Core owns memory and a provider-agnostic LLM gateway (fallback across cloud and
  self-hosted models, so no single vendor owns your AI); the SLM absorbs the actual
  operational pain of running that infrastructure; Modules inherit both instead of
  rebuilding them, so a new capability stays small.
- **What.** A self-hosted AI platform you install on your own hardware: chat, a private
  RAG knowledge base, a fleet-management dashboard, and installable modules — AutoBot
  Company OS and Codebase Analytics — with the Transcriber as an extension of Knowledge. Apache-2.0, no subscription.

---

## Governance, EU AI Act, NIS2 & ISO 42001/14001 Fit

AutoBot's governance primitives (RBAC, MFA, a secrets vault, review gates, budgets, audit
logging, retention policies, and verified backup/restore — see
`autobot-backend/security/enterprise/compliance_manager.py`,
`autobot_shared/secrets_vault.py`, `autobot-slm-backend/services/backup.py`) were built for
GDPR/SOC2/ISO27001. The same architecture — self-hosted data, a provider-agnostic LLM
gateway, and human-oversight-capable governance — maps onto the EU AI Act's data-governance
and human-oversight expectations, NIS2's Article 21 security measures, and ISO/IEC 42001's
AI-management-system expectations, more directly than a third-party SaaS API can. The fit is
narrower and structural-only for ISO 14001 (environmental management) — who controls the
hardware/energy variables, not a measured environmental benefit.

**This is not a compliance certification.** No risk-tier classifier, technical-
documentation generator, Art.-12-shaped log schema, AI risk register, or environmental
telemetry exists yet. See
[EU AI Act, NIS2 & Governance Fit](EU_AI_GOVERNANCE.md) for exactly what's covered today and
what's still a gap.

---

## Related

- [Architecture Overview](README.md) — component-level system architecture
- [Distributed Architecture](DISTRIBUTED_ARCHITECTURE.md) — multi-node deployment
- [SSOT Configuration](SSOT_CONFIGURATION_ARCHITECTURE.md) — single source of truth
- [Company OS](../llc/_index.md) — the flagship module
- [Umbrella: modular framework](https://github.com/mrveiss/AutoBot-AI/issues/23839) — the work towards these boundaries
- [EU AI Act, NIS2 & Governance Fit](EU_AI_GOVERNANCE.md) — governance architecture vs. EU AI Act, NIS2 and ISO obligations
- [Glossary](../GLOSSARY.md) — terminology, including SLM and Company OS
