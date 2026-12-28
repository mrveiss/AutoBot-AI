# Company workspace (docs, databases, boards) and knowledge-base integration

Research doc. Flowplan is named openly: the owner adopted it as a Company OS plugin (2026-12-18) and approved naming it in the repo. Target path when committed: `docs/research/company-workspace-and-kb-integration.md`.

## Source Analysis: Flowplan (https://github.com/yannicschuller/flowplan, AGPL-3.0, TypeScript)

Named openly: the owner adopted it as a Company OS plugin on 2026-12-18, so it is part of AutoBot's stack.

### What It Is
Flowplan, from an independent developer: a single page tree holding block documents, structured databases with many views (table, board, calendar, timeline, gallery, chart, form), whiteboards, daily journals, tickets and sprints, plus a no-code workflow canvas and optional AI. Young (about 2.5 months), released every few days, mostly AI-authored.

### Architecture & Key Patterns
- One container per organisation; SQLite by default, optional PostgreSQL and a clustered mode with Redis and object storage.
- Realtime editing on Yjs with a ProseMirror-based editor; documents export to Markdown with YAML frontmatter.
- Per-space, per-page and per-record permissions enforced in one module that REST, the MCP server, workflows and AI all go through.
- Integration surface: token-scoped REST with an OpenAPI description, signed webhooks, and an MCP server exposing about 35 tools that act with the token owner's rights.

### Notable Implementation Details
- Hybrid retrieval: full-text terms and optional embeddings, rankings fused, passages chosen under a budget and numbered; answers may only link to the listed sources.
- Access applied at query time: vectors are stored once, and permissions, private records, locked pages and personal AI exclusions filter candidates before any text reaches a prompt.
- Hash-only embedding store: a hash per chunk, never the text; unchanged chunks keep their vectors, a model change rebuilds.
- The vector index is a derived projection, kept current by a database trigger, excluded from backups and rebuilt in the background on startup.
- Embeddings only use the admin-chosen provider; queries embed with the same provider as the index.

### Strengths
Breadth of the workspace surface; permission discipline carried into AI and integrations; portable data; low operational footprint.

### Weaknesses / Limitations
Very young with high churn; one human maintainer; very large single files; a stack different from AutoBot's; copyleft licence obligations when modified and served.

### Visible vs Hidden Metrics
- **Visible:** feature counts, tool counts, concurrency figures — self-reported.
- **Hidden:** owning a second product in a foreign stack; tracking a fast-moving API; licence obligations on modification; two knowledge stores and two permission models to reconcile.
- **Weighing:** adopting the code is vetoed by hidden costs; running a workspace as a separate service over MCP/REST, or adopting the retrieval and access patterns, keeps most of the value.

## AutoBot Comparison: Flowplan → AutoBot (focus: knowledge-base and Company OS integration)

Checked against `origin/main` @ 9dc44cf63f.

### What AutoBot already has
| Area | AutoBot today | Evidence |
|---|---|---|
| Project work tracking | Work items, hierarchy, relations, Kanban/Sprint boards, sprints, goals, decisions, routines | `autobot-backend/llc/models/{work_item,board,sprint,goal}.py`, `llc/api/{boards,sprints,decisions}.py` |
| Company-scoped KB | Canonical collections `company:/project:/sprint:/work_item:/agent:` with lifecycle and merge; finished work products indexed into `project:{id}`; write guard against writing into an ancestor company's KB | `llc/kb/collections.py`, `llc/kb/artifact_ingestor.py`, `llc/kb/write_guard.py` |
| Per-agent wiki | Markdown entries per agent and namespace, injected into heartbeat prompts | `llc/models/agent_wiki.py` |
| Access checked when a search runs | `ScopeLevel` private/shared/group/organization/system/public, `filter_accessible_facts`, ACL epoch | `knowledge/ownership.py:603`, `knowledge/acl_epoch.py` |
| Connector framework | Registry with categories (`wiki`, `knowledge base`), incremental sync by timestamp and content hash, retry, checkpoints | `knowledge/connectors/base.py:394`, `notion.py`, `confluence.py`, `CONNECTORS.md` |
| External MCP client | Admin-registered external MCP servers (stdio, SSE, HTTP) with per-server RBAC; credentials in the connector credential store | `services/mcp_external_servers.py` (#11542) |
| Outbound PM sync | Work item changes pushed to Jira/Trello/Asana/Azure DevOps | `llc/sync/outbound_sync.py` |
| Citations limited to listed sources | The research synthesizer removes made-up citation markers | `services/research/synthesizer.py:74` |

### What AutoBot lacks (the actual gap)
1. **Human-facing company documents.** No collaboratively edited pages or company wiki. `canvas/` is a notebook of Vega chart cells, and the agent wiki belongs to one agent. The frontend has no TipTap, Yjs or ProseMirror dependency (`autobot-frontend/package.json`).
2. **Structured databases with custom properties and views** (table, calendar, timeline, gallery, form). Boards cover work items only.
3. **Whiteboards, journals, forms.** None found.
4. **Company OS agents cannot use external MCP servers.** The registry serves chat tools only; `llc/agent_tools.py`, `llc/services/role_tool.py` and `company_tool.py` contain no MCP wiring.
5. **Connector sync drops deletions.** `knowledge/connectors/base.py:504` counts a `deleted` change and returns without removing the fact. A deleted page stays searchable. This is one more sighting for **#17538** ("Detect first … a deleted Confluence page … leave the fact in place"), not a new defect.
6. **Connector content is visible to everyone.** `stamp_if_document` marks all connector content `visibility: system` (`knowledge/ingestion_visibility.py`). A workspace's per-page permissions would be flattened into "every signed-in user". The home for the fix already exists: **#19512** item 7 (connector content goes to the connector owner's company bucket, never `system`; importing source permissions is tracked in #13629).

### What We Can Adopt
| # | Candidate | Where it applies | Already-exists audit | Visible benefit | Hidden cost | Verdict | Effort |
|---|---|---|---|---|---|---|---|
| A1 | **Run the workspace as a separate service, unmodified**, with Company OS keeping the master copy of work items | deployment plus the integration below | Gaps 1–3: no editor, database or whiteboard code in AutoBot | Docs, databases and whiteboards in days instead of months | A second login and permission system; tracking an API that changes every 2–3 days; AGPL only if we modify it | **Adopt with conditions**: unmodified image, versions pinned, its tickets/sprints module switched off (Company OS work items stay the master copy) | moderate |
| A2 | **Workspace KB connector** (`connector_type: workspace`, categories `wiki` and `knowledge base`) using its REST API, OpenAPI and signed webhooks; Markdown with frontmatter as the content | `knowledge/connectors/`, modelled on `notion.py` | Notion and Confluence connectors exist; none for this kind of workspace | Company documents and databases become searchable from chat and agent heartbeats | Depends on #19512 item 7 and #17538 (deletion); until both land it would leak private pages and keep deleted ones | **Adopt, blocked by #19512 and #17538** | moderate |
| A3 | **Map workspace permissions to KB scopes:** space→company or team bucket, page shared→group/shared, private records and "closed to AI" pages→not ingested | the #19512 bucket model | `ScopeLevel` exists; no import of source permissions | The KB enforces the same rules as the workspace | Two permission models must be mapped and kept in step (ACL epoch bump on changes) | **Adopt as a #19512 child** | moderate |
| A4 | **Company OS agents use the workspace's MCP server** (read_page, query_database, create_page, append_to_page), each with a per-role token | `llc/agent_tools.py` plus `services/mcp_external_servers.py` | Gap 4 | Agents write meeting notes, reports and decision pages where people read them | A per-role token for each agent; agents' write rights need an approval gate | **Adopt**: allowing external MCP for Company OS roles is useful beyond this tool | moderate |
| A5 | **Store a pointer and content hash for sources we control.** A self-hosted workspace is "ours" in the #17538 policy table, so the KB keeps a pointer and hash, not a second copy | #17538 retention policy | #17538 defines the table; the workspace is a new row | No copy drifting away from the original | None beyond #17538 | **Adopt: record it on #17538** | trivial |
| A6 | Citations limited to listed sources on every KB answer path, not only research | chat/agentic KB answers | Exists in `services/research/synthesizer.py`; I did not check whether the chat KB path applies it | No made-up links | — | **Verify first** (unknown, not a gap claim) | trivial to check |
| A7 | Build native documents, databases and whiteboards inside Company OS (Vue, with collaborative editing) | `autobot-frontend`, `llc/` | Gaps 1–3 | One stack, one permission model, no AGPL question | Months of work rebuilding a workspace product; long maintenance | **Rejected by hidden costs for now**; reconsider if A1's pilot fails | significant |

### What We Already Do Better
- **Company and agent scoping:** company/project/sprint/work-item/agent collections plus the ancestor write guard (`llc/kb/write_guard.py`). Flowplan has no sub-company or agent principals.
- **Work management for agents:** work items with gated done, approvals, budgets, heartbeats and handoff briefs. Its tickets/sprints are made for people; they would duplicate Company OS and must not become a second master copy.
- **Connector breadth and egress control:** Drive, OneDrive, Nextcloud, GitLab, Gitea, Slack, Jira and Confluence, all through the guarded egress policy (`knowledge/connectors/egress.py`).

### Gaps & Opportunities (by impact)
1. #19512 item 7 plus A3: required before any workspace content enters the KB.
2. #17538 "detect first", now with the `base.py:504` connector deletion drop as a sighting.
3. A4: external MCP for Company OS roles.
4. A2: the workspace connector (blocked by 1 and 2).
5. A1: the pilot deployment, a user decision (licence, login integration, which modules are switched on).

### Specific Code/Files Affected
- `autobot-backend/knowledge/connectors/base.py:504`: remove the fact or mark its `source_state` on `deleted` (#17538).
- `autobot-backend/knowledge/ingestion_visibility.py`: connector content gets the owner company's bucket, not `system` (#19512).
- `autobot-backend/knowledge/connectors/workspace.py` (new) and the registry, `CONNECTORS.md` category map.
- `autobot-backend/llc/agent_tools.py`, `llc/services/role_tool.py`: let roles use admin-registered external MCP servers.
- Deployment (A1) goes through the builtin updater path, never ad-hoc shell.

## Linked issues

- #23335 Umbrella: Flowplan as a Company OS plugin — documents, databases and whiteboards, connected to the KB
- #23353 feat(plugins): service plugins — a Company OS plugin that is an outside container (first: Flowplan), enabled per company
- #23355 Updater: the builtin updater cannot deploy or update a container — docker role excluded from code sync, deploy endpoint has no UI
- #23356 feat(auth): AutoBot signs people in to Flowplan as its trusted sign-in proxy — no direct Flowplan sign-in, embedded in Company OS
- #23336 feat(kb): connector content keeps the source's permissions — map Flowplan space/page/record access onto KB buckets
- #23337 feat(connectors): KB connector for Flowplan — webhook-driven sync, pointer + hash, company-scoped
- #23338 feat(company-os): roles can call admin-registered external MCP servers — per-role credential, allowlist, approval on writes
- #17538 Knowledge retention and central storage: copy what we do not control, and detect a vanished source first
