# What belongs in the SLM and what belongs in the main app

**The rule.** The SLM manages settings of the whole installation. The main app serves the people who use it, and a
setting stays there only when it is that person's own. Owner ruling of 2026-09-29 (#17811); the SLM is a separate,
admin-only server panel with shared users (#19843, [ADR-012](../adr/012-slm-first-and-separate.md)).

| You are adding | It goes in |
|---|---|
| a setting that changes the installation for everybody: providers, keys, pricing, feature flags, connections | `autobot-slm-frontend/src/views/settings/` |
| a setting of one person: appearance, language, notifications, devices, presets, privacy | the main app's preferences |
| a screen with something in it for an ordinary user | the main app |
| a third web app | nowhere; shared parts go in `libs/autobot-ui` |

## How a guard tells them apart

By asking who the backend answers, not what a file is called. A surface of the main app is **admin-only** when an
ordinary user gets nothing from it but refusals. `repo_tests/_admin_only_surfaces.py` finds them with three rules:

| Rule | A surface is admin-only when |
|---|---|
| `route` | every route record that shows the screen requires an administrator, itself or through a parent record |
| `panel` | it is a component of the preferences screen, it calls the backend, and every call with a known route requires an administrator |
| `backend` | the router lets everybody open the screen, or no route shows it yet, and every call with a known route, of the screen, its components and the screens shown inside it, requires an administrator |

One call an ordinary user may make clears a panel or a screen, so a personal view may read a platform value.

A call is matched by its verb and its whole path against the routes as the application serves them
(`repo_tests/_served_routes.py`: registry mount, each router's prefix, each `include_router`). A route requires an
administrator when a gate named in `repo_tests/_admin_gates.py` is among its dependencies, those of the routers above
it included. Every other dependency with "admin" in its name has to be listed there too, as one that lets somebody
else through. Where two handlers disagree about one path, or a call fits routes of both kinds, there is no answer, and
no answer never counts as open.

### Why these three rules

Each simpler signal was measured over the 121 screens (every view and every component a route shows) on `main` at
`118634e9e4`:

| Signal | Of the six surfaces in #17811 | Why it is not enough |
|---|---|---|
| the file name starts with `Admin` | misses `SettingsView` | sees a name, so a new surface avoids it with another name |
| the translation key's group | the two groups of `SettingsView` sections | another name, and the Telegram section, added since, is in neither group |
| the screen reaches a write that the backend gates for administrators | misses `AdminPermissionScopesView` (no calls at all) and `AdminSandboxView` (no such write) | flags 37 other screens, chat and the knowledge browser among them, and inside `SettingsView` also the `language`, `voice` and `privacy` sections; over half of the backend's routes carry an admin gate |
| every route of the screen requires an administrator | misses `SettingsView` | kept, as the `route` rule |
| a component whose every call with a known route requires an administrator, anywhere | misses `AdminPermissionScopesView` and `AdminSandboxView` | also flags 40 components that are not listed surfaces and are shown by a screen that is not listed, upkeep panels among them; kept for the preferences, as the `panel` rule, and for a whole screen, as the `backend` rule |

Together the rules flagged all six when measured. Inside `SettingsView` they now flag one panel, the superadmin's
shared-token revoke under `apikeys`; the feature flag and Telegram sections, the connection settings and the API key
wizard have moved. They flag nothing in `appearance`, `language`, `voice`, `webresearch`, `connection`,
`notifications`, `privacy`, `devices` and `presets`.

## The list of what exists today

`repo_tests/_admin_only_baseline.py` records the surfaces that are still in the main app. The guard fails on a surface
that is not listed and on an entry that is no longer admin-only. An entry leaves in one of two ways:

- the surface moves to the SLM, or
- the server answers ordinary users, because the screen is theirs after all.

The list only shrinks against the base commit, with one way through that the review of the change sees: a line in
`FREEZE_ONCE` that says why the key is added and names the issue. That line is for a recorded screen or panel that was
renamed, moved or split (the old key leaves in the same change), for a screen that becomes admin-only because the server
now refuses others, and for a guard that reads more than it did. A new screen for administrators goes to the SLM
instead.

The same file lists, as `UNKNOWN_ROUTES`, the routes the guard cannot answer for, such as those registered by a call.
The list is exact both ways and shrinks the same way.

The guard also fails on a screen that the router opens to everybody while every call with a known route, of the screen
and its components, requires an administrator. A screen with one call an ordinary user may make is not caught, even when
the data it shows is refused to them.

## Screens for administrators that await a home (#24383)

The server's rule decides: these are for administrators (`admin` or `superadmin`, the same two roles on both sides),
because the data they show is refused to everybody else. The project page also calls a few routes that ask only for a
sign-in. Their route records say `meta.admin`, and no menu, tab or link offers them to anybody else. Whether any of
them should answer ordinary users is a separate decision, made route by route.

| Screens | Routes they call |
|---|---|
| codebase analytics: project list, project page, code review, code quality, code generation, technical debt, evolution | `/analytics/codebase/*`, `/code-review/*`, `/quality/*`, `/code-generation/*`, `/debt/*`, `/evolution/*` |
| business intelligence, conversation flow, log patterns, performance, pre-commit hooks | `/advanced/*`, `/analytics/cost`, `/analytics/agents`, `/analytics/behavior`, `/analytics/export`, `/conversation-flow`, `/log-patterns`, `/performance`, `/precommit` |
| threat intelligence and its settings, audit logs, error monitoring | `/security/*`, `/admin/event-logs`, `/errors/*` |
| browser automation, experiments | `/browser/*`, `/research-browser/*`, `/autoresearch/*` |
| preferences: shared sign-in token revoke | `/llm-auth/{provider}/shared` |

The revoke panel stays in the list although it is shown to a superadmin only, because the guard does not read `v-if`.

Settings > Provider Keys asks two places whether a key is stored: the SLM's `GET /secrets/provider-keys/status`,
which lists the main backend's System vault with the SLM's service identity and answers name and yes/no for the names
in `autobot_shared/llm_provider_key_names.py`, and the main backend's `GET /secrets/` for its file store.

### What cannot move to the SLM yet (#17813)

The system-wide provider accounts and the shared-token revoke stay in the main app's preferences. An SLM session does
not carry what their routes ask for:

- the revoke requires a superadmin (`api/provider_auth.py`), and an SLM session's role is `admin` or `user`
  (`services/api_key_authority.py`, `role_for_user`);
- a system-wide account belongs to the caller's organisation (`api/provider_auth_scope.py`, `subject_for`), and an SLM
  session names none, so it would read and write the shared token instead of the organisation's;
- a redirect sign-in must return to the main app's callback and be completed by the person who started it.

## Screens that have moved to the SLM

| Was in the main app | Now in the SLM | Moved by |
|---|---|---|
| `/admin/pricing` | Settings > Model Pricing | #17815 |
| `/admin/sandbox` | Settings > Sandbox | #17815 |
| `/admin/mcp-servers` | Settings > MCP Servers (external servers and client tokens); built-in bridges stay under Tools > MCP Registry | #17814 |
| `/admin/system-health` | Monitoring > Backend Health, panel Sources | #12637 |
| preferences, Feature Flags section: enforcement mode, endpoint overrides, history, violation figures | Settings > Feature Flags | #17813 |
| preferences, Feature Flags section: background scheduler switches | Settings > Schedulers | #17813 |
| preferences, Telegram section | Settings > Telegram | #17813 |
| preferences, Connection section: desktop connection settings | Settings > Desktop Connection | #17813 |
| preferences, API Keys section: key setup wizard | Settings > Provider Keys | #17813 |

A preference section had no address of its own, so none of these leaves a redirect. An old address stays as a guarded route that sends an administrator to the SLM (`router/slmRedirectRoutes.ts`). The
SLM's non-English locales are generated from the main app's by matching the English text
(`scripts/lift_locale_translations.py`), so a moved screen's strings stay in the main app's locale files as the source
for the SLM's (`admin.mcpServers`, `admin.pricing`, `sandboxFileTree`, `admin.systemHealth`, `featureFlags`, `schedulers`,
`settings.telegramPanel`, `desktop.connectionSettings`, `settings.apiKeys`). Deleting them there loses the translations.

## What the guard does not see

- **A panel that mixes both.** `TelemetrySettingsPanel` in the `privacy` section has one call everybody may make. Its
  write, which is refused to non-administrators, does not flag it.
- **An admin-only panel inside an open screen other than the preferences.** The upkeep tools in the knowledge screens
  are examples.
- **A section written directly in `SettingsView`.** Only its child components are judged one by one.
- **A client handed to a child as a prop.** The child's calls through it are not read (`KnowledgeSearchResults`).
- **A component shown through `<component :is>` from a list in a `.ts` file.** It is not attached to a screen.
- **A refusal that is not a named gate**: a check inside a handler, middleware, a dependency added by
  `router_registry/route_dependencies.py`, or `meta.minRole` on a route record. None of them flags a surface.
- **A call it cannot follow**: a path built at run time, a client reached under another name, a WebSocket. Such a call
  neither flags nor clears a surface.
- **Administration of something smaller than the installation.** `AdminConversationsView` reviews the conversations of
  one organisation. It requires an administrator, so it is on the list like the rest. ADR-012 keeps `/admin` for
  administration of the main app itself; where that ends and the SLM begins is a decision for the owner, and until it
  is made the guard admits no new screen of either kind.

A route record the guard cannot read fails the build, so that it is not taken for a screen that is open or absent.

## The other guards of the boundary

| Guard | Where |
|---|---|
| exactly two Vite apps; a config that builds a library is not an app | `repo_tests/slm_boundary_19843_test.py` |
| no written-out path into the SLM, and no use of its address or its client beyond the admin link and the recorded places | `repo_tests/slm_boundary_19843_test.py` |
| every SLM route requires an administrator, apart from login and SSO | `autobot-slm-frontend/src/router/adminOnly.test.ts` |
| every SLM router has a gate, apart from the open ones listed in its `main.py` | `autobot-slm-backend/tests/api/test_prometheus_scrape_is_unauthenticated_14339.py` |
| every mount of a gated router takes the admin gate, and only the listed routers also take the agent key | `autobot-slm-backend/tests/api/admin_gate_named_19843_test.py` |
| the admin gate refuses a user who is not an administrator | `autobot-slm-backend/tests/api/test_slm_gate_admin_only_20631.py` |
