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
| `panel` | it is a component of the preferences screen, it calls the backend, and every call it makes requires an administrator |
| `backend` | the router lets everybody open the screen, or no route shows it yet, and every call of the screen, its components and the screens shown inside it requires an administrator |

One call an ordinary user may make clears a panel or a screen, so a personal view may read a platform value. Whether a
route requires an administrator is read from its handler in the backend: the named dependencies are in
`repo_tests/_admin_gates.py`.

### Why these three rules

Each simpler signal was measured first, over the 121 screens (every view and every component a route shows) on `main`
at `118634e9e4`:

| Signal | Of the six surfaces in #17811 | Why it is not enough |
|---|---|---|
| the file name starts with `Admin` | misses `SettingsView` | sees a name, so a new surface avoids it with another name |
| the translation key's group | the two groups of `SettingsView` sections | another name, and the Telegram section, added since, is in neither group |
| the screen reaches a write that the backend gates for administrators | misses `AdminPermissionScopesView` (no calls at all) and `AdminSandboxView` (only open calls) | flags 34 other screens, chat and the knowledge browser among them, and inside `SettingsView` the `privacy` and `language` sections; over half of the backend's routes carry an admin gate |
| every route of the screen requires an administrator | misses `SettingsView` | kept, as the `route` rule |
| a component whose every call requires an administrator, anywhere | misses `AdminPermissionScopesView`, `AdminSandboxView` and `AdminUsersView` (one open call) | also flags 32 upkeep panels inside open screens; kept for the preferences, as the `panel` rule, and for a whole screen, as the `backend` rule |

Together the rules flag all six. Inside `SettingsView` they flag panels of `apikeys`, `connection` and `featureflags`,
and none of `appearance`, `language`, `notifications`, `privacy`, `devices` and `presets`.

## The list of what exists today

`repo_tests/_admin_only_baseline.py` records the surfaces that are still in the main app. It only shrinks: the guard
fails on a surface that is not listed, on an entry that is no longer admin-only, and on an entry added over the base.
An entry leaves in one of two ways:

- the surface moves to the SLM, or
- the backend route behind it opens to ordinary users, because the screen is theirs after all.

The last group on the list is not judged to be server-wide. Those screens are open in the router while the backend
refuses an ordinary user every call, so one of the two sides is wrong, and each needs that decision.

## What the guard does not see

- **A panel that mixes both.** `TelemetrySettingsPanel` in the `privacy` section reads an open route and writes a
  setting of the whole installation. One open call clears it.
- **An admin-only panel inside an open screen other than the preferences.** The upkeep tools in the knowledge screens
  are examples.
- **A route the backend forgets to gate.** It reads as open.
- **Administration of something smaller than the installation.** `AdminConversationsView` reviews the conversations of
  one organisation. It requires an administrator, so it is on the list like the rest. ADR-012 keeps `/admin` for
  administration of the main app itself; where that ends and the SLM begins is a decision for the owner, and until it
  is made the guard admits no new screen of either kind.
- **A call whose path it cannot follow.** Such a call neither flags nor clears a surface, and the failure message
  names it.

## The other guards of the boundary

| Guard | Where |
|---|---|
| exactly two Vite apps; a config that builds a library is not an app | `repo_tests/slm_boundary_19843_test.py` |
| no written-out path into the SLM, and no use of its address beyond the admin link and the recorded places | `repo_tests/slm_boundary_19843_test.py` |
| every SLM route requires an administrator, apart from login and SSO | `autobot-slm-frontend/src/router/adminOnly.test.ts` |
| every SLM router has a gate, apart from the open ones listed in its `main.py` | `autobot-slm-backend/tests/api/test_prometheus_scrape_is_unauthenticated_14339.py` |
| that gate is the admin gate, and only the listed routers also take the agent key | `autobot-slm-backend/tests/api/admin_gate_named_19843_test.py` |
| the admin gate refuses a user who is not an administrator | `autobot-slm-backend/tests/api/test_slm_gate_admin_only_20631.py` |
