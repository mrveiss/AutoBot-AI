# Enterprise Knowledge Base Connectors — Operator Setup Guide

> Issue #10538 — Slack, Confluence and Jira ingestion connectors for the AutoBot
> knowledge base.

This guide is for operators wiring the enterprise Knowledge Base (KB) connectors
that ingest **Slack** channel/thread history, **Confluence** wiki pages and
**Jira** issues (with comments) into the KB so they become searchable via
`kb.search`.

All connector types, config fields and API endpoints below are cited to the
setting or function that reads them. No credentials are invented, and the
config keys documented here are the ones the connectors actually read — see
[Auth-field alignment](#auth-field-alignment) for how that is kept true.

## Important: disabled by default in production

These three connectors reach third-party SaaS APIs and ship **disabled by
default**. They are registered with `ConnectorRegistry` only when the
`kb_enterprise_connectors` feature flag is enabled
(`_FEATURE_GATED_MODULES` in `autobot-backend/knowledge/connectors/registry.py`). Until the flag is
on, `ConnectorRegistry.get_registered_class()` returns `None` for these types
and `POST /api/knowledge_base/connectors` returns **422**
(`validated_connector_auth` in `autobot-backend/api/_connector_auth_validation.py`).

All KB connector endpoints require admin permission
(`check_admin_permission`, a dependency of the router in
`autobot-backend/api/knowledge_connectors.py`).

## Step 1 — Enable the feature flag

Set the environment variable on every backend node that must serve these
connectors, then restart the backend:

```bash
export AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS=true
```

The flag `kb_enterprise_connectors` is defined in
`autobot_shared/feature_flags.py` (`_SUBSYSTEM_FLAG_MAP`); it defaults to
`False` (opt-in). Feature env vars follow the `AUTOBOT_FEATURE_<NAME>` pattern.

For **offline testing** of the shared sync pipeline without any live
credentials, a credential-free `mock` connector is available behind a separate
flag (`kb_mock_connector`):

```bash
export AUTOBOT_FEATURE_KB_MOCK_CONNECTOR=true
```

The `mock` connector replays local JSON fixtures with zero network access and
exercises the exact same `sync()` pipeline the enterprise connectors use
(`MockConnector` in `autobot-backend/knowledge/connectors/mock.py`). Do **not** enable the
mock flag in production — the gate exists purely to keep `mock` out of the
production connector-type listing.

## Step 2 — Obtain credentials

### Slack

The Slack connector calls the Slack Web API with a bearer bot token
(`SlackConnector._slack_post` in `autobot-backend/knowledge/connectors/slack.py`).

- Create a Slack app and a **bot token** (`xoxb-...`) with the
  `channels:history`, `groups:history` and `channels:read` scopes.
- Collect the **channel IDs** you want ingested (the `channel_ids` setting).
- The token is verified via `auth.test`; history is read via
  `conversations.history` / `conversations.replies`
  (`test_connection`, `_history` and `_replies`).

### Confluence (Atlassian Cloud)

The Confluence connector uses HTTP Basic auth (account email + API token)
against the Confluence REST API (`AtlassianConnector._request` in `atlassian_base.py`).

- Create an **Atlassian API token** at your Atlassian account security page.
- Note your Atlassian **account email** (used as the Basic-auth login).
- Determine the site **base URL including `/wiki`**, e.g.
  `https://your-domain.atlassian.net/wiki` (the `base_url` setting).
- Collect the **space keys** to sync (the `space_keys` setting).

### Jira (Atlassian Cloud)

The Jira connector uses the same Atlassian API-token + email Basic auth against
the Jira REST API v3 (`AtlassianConnector._request` in `atlassian_base.py`).

- Reuse (or create) an **Atlassian API token**.
- Note your Atlassian **account email**.
- Determine the site **base URL without `/wiki`**, e.g.
  `https://your-domain.atlassian.net` (the `base_url` setting).
- Collect the **project keys** to sync (the `project_keys` setting), or supply an
  explicit `jql` override (the `jql` setting).

## Step 3 — Connector config fields

Each connector reads its settings from the `config` object of the create
request (`ConnectorConfig.config`). The tables below list the **exact keys each
connector's `__init__` reads**, with their defaults and the attribute that holds each.

### Slack config keys

| Key | Required | Default | Read in `__init__` as |
|---|---|---|---|
| `token` | yes | `""` | `SlackConnector._token` |
| `channel_ids` | yes | `[]` | `SlackConnector._channel_ids` |
| `sync_threads` | no | `True` | `SlackConnector._sync_threads` |
| `oldest` | no | `"0"` | `SlackConnector._oldest` |
| `page_size` | no | `200` | `SlackConnector._page_size` |
| `slack_api_base` | no (testing) | `https://slack.com/api` | `SlackConnector._base_url` |

`token` is the canonical `BearerAuth` field (`BearerAuth` in `connector_auth.py`) — see
[Auth-field alignment](#auth-field-alignment).

**Edited and newly answered messages.** An incremental sync lists messages from
`AUTOBOT_SLACK_LOOKBACK_DAYS` days (default 7) before the last sync, and reads again those of them that
were edited or got a new reply since then. Older messages, and edits of replies, need a full refresh.

**Run status.** A Slack, Confluence or Jira listing that fails on any page, or whose answer is not whole,
makes the run `partial`, and `last_sync_at` stays — see
[`CONNECTORS.md`](../../autobot-backend/knowledge/connectors/CONNECTORS.md#what-a-sync-run-reports).

### Confluence config keys

| Key | Required | Default | Read in `__init__` as |
|---|---|---|---|
| `base_url` | yes | `""` | `AtlassianConnector._base_url` |
| `username` | yes | `""` | `AtlassianConnector._email` |
| `password` | yes | `""` | `AtlassianConnector._api_token` |
| `space_keys` | yes | `[]` | `ConfluenceConnector._space_keys` |
| `page_size` | no | `25` | `ConfluenceConnector._page_size` |

`username`/`password` are the canonical `BasicAuth` fields
(`BasicAuth` in `connector_auth.py`) — `username` holds the Atlassian account email and
`password` holds the API token.

### Jira config keys

| Key | Required | Default | Read in `__init__` as |
|---|---|---|---|
| `base_url` | yes | `""` | `AtlassianConnector._base_url` |
| `username` | yes | `""` | `AtlassianConnector._email` |
| `password` | yes | `""` | `AtlassianConnector._api_token` |
| `project_keys` | yes | `[]` | `JiraConnector._project_keys` |
| `jql` | no (overrides project keys) | `""` | `JiraConnector._jql_override` |
| `page_size` | no | `50` | `JiraConnector._page_size` |

Same `BasicAuth` mapping as Confluence: `username` = Atlassian account email,
`password` = API token.

## Step 4 — Register a connector and run the first sync

Connectors are created through the admin KB API. The request body schema is
`CreateConnectorRequest`
(`autobot-backend/knowledge/schemas/connectors.py`): `connector_type`,
`name`, `config`, plus optional `enabled`, `verification_mode`,
`schedule_cron`, `include_patterns`, `exclude_patterns`, `max_concurrency`,
`secret_id`.

### 4a — Verify the type is registered

```bash
curl -s -X GET https://<backend-host>/api/knowledge_base/connector_types
```

With the flag on, `slack`, `confluence` and `jira` appear in the list
(`list_connector_types` in `autobot-backend/api/knowledge_connectors.py`). If they are absent,
the flag is not active on that node.

### 4b — Create the connector

`POST /api/knowledge_base/connectors` validates the type, validates the config
against the connector's declared auth schema, runs `test_connection()`, and
only persists on success (`create_connector` in `knowledge_connectors.py`). A failed
connection test returns **400** and the connector is not saved.

Slack example:

```bash
curl -s -X POST https://<backend-host>/api/knowledge_base/connectors \
  -H 'Content-Type: application/json' \
  -d '{
        "connector_type": "slack",
        "name": "Engineering Slack",
        "config": {
          "token": "<SLACK_BOT_TOKEN>",
          "channel_ids": ["C0123456789"]
        }
      }'
```

Confluence example:

```bash
curl -s -X POST https://<backend-host>/api/knowledge_base/connectors \
  -H 'Content-Type: application/json' \
  -d '{
        "connector_type": "confluence",
        "name": "Team Wiki",
        "config": {
          "base_url": "https://your-domain.atlassian.net/wiki",
          "username": "<ATLASSIAN_EMAIL>",
          "password": "<ATLASSIAN_API_TOKEN>",
          "space_keys": ["ENG", "OPS"]
        }
      }'
```

Jira example:

```bash
curl -s -X POST https://<backend-host>/api/knowledge_base/connectors \
  -H 'Content-Type: application/json' \
  -d '{
        "connector_type": "jira",
        "name": "Delivery Tracker",
        "config": {
          "base_url": "https://your-domain.atlassian.net",
          "username": "<ATLASSIAN_EMAIL>",
          "password": "<ATLASSIAN_API_TOKEN>",
          "project_keys": ["ABC", "XYZ"]
        }
      }'
```

The response returns a generated `connector_id`
(`create_connector`). Save it for the next steps.

### 4c — Trigger the first sync

Sync runs as a background task (`trigger_sync` in `knowledge_connectors.py`).
`incremental` defaults to `true`; for the first
full ingest pass `incremental=false`:

```bash
curl -s -X POST \
  "https://<backend-host>/api/knowledge_base/connectors/<connector_id>/sync?incremental=false"
```

A `mock` connector is handy to prove the pipeline first (with
`AUTOBOT_FEATURE_KB_MOCK_CONNECTOR=true`), since `MockConnector` does not
override `sync()` and runs the identical inherited pipeline offline.

### 4d — Verify ingestion

- **Re-test the connection** on demand:

  ```bash
  curl -s -X POST https://<backend-host>/api/knowledge_base/connectors/<connector_id>/test
  ```

  Returns `{ "healthy": true|false }` (`test_connector_connection`).

- **In-flight job state** (`get_connector_job`, 404 when no job is
  active):

  ```bash
  curl -s -X GET https://<backend-host>/api/knowledge_base/connectors/<connector_id>/job
  ```

- **Sync history** — status, added/updated/deleted counts, errors, duration
  (`get_sync_history`):

  ```bash
  curl -s -X GET "https://<backend-host>/api/knowledge_base/connectors/<connector_id>/history?limit=20"
  ```

- **Aggregate health** across all live connectors
  (`connectors_health`):

  ```bash
  curl -s -X GET https://<backend-host>/api/knowledge_base/connectors/health
  ```

Change-detection checkpoints are stored in Redis (knowledge DB) via the shared
`_load_ts()` / `_store_ts()` helpers that every connector inherits
(`SyncMarks` in `sync_marks.py`). The default key prefix is
`connector:<connector_type>:ts:` (`SyncMarks._ts_redis_key`) — i.e.
`connector:slack:ts:`, `connector:confluence:ts:`, `connector:jira:ts:` — each
with a 30-day TTL (`_TS_REDIS_TTL_SECONDS`).

## Auth-field alignment

The credential-handling layer and the connector bodies read the **same**
config keys, so the examples above are the correct, currently-working request
shape:

- The create endpoint validates the request `config` against the connector's
  declared `auth_schema()` and requires those schema fields to be present
  (`validated_connector_auth`, which uses `validate_config_against_schema` in
  `autobot_shared/auth/connector_auth.py`). It then extracts the
  schema's sensitive fields into the encrypted credential store and strips them
  from the stored config (`plan_new_credential`).
- Slack declares `BearerAuth`, whose sensitive/required field is `token`
  (`SlackConnector.auth_schema`) — `SlackConnector.__init__`
  reads the same `token` key.
- Confluence and Jira declare `BasicAuth`, whose fields are `username` and
  `password` (their `auth_schema` methods) — `AtlassianConnector.__init__`
  reads the same `username`/`password` keys for both.

This alignment was fixed in #12225 (tracked from #12221), which renamed the
per-connector reads to match the declared schema; prior to that fix, a request
that satisfied the connector docstrings (`bot_token` / `email` + `api_token`)
would not have satisfied auth-schema validation. That mismatch no longer
exists in the current code.

## Troubleshooting

| Symptom | Likely cause | Where to look |
|---|---|---|
| `422` on create, type "not registered" | `kb_enterprise_connectors` flag off on that node | `validated_connector_auth` |
| `422` "Auth config invalid" | Missing auth-schema field (`token` / `username` + `password`) | `validated_connector_auth`; `validate_config_against_schema` |
| `400` "Connection test failed" | Bad/expired token, wrong `base_url`, no channel/space/project access | `test_connection` of each connector |
| Empty sync (no facts) | Wrong `channel_ids` / `space_keys` / `project_keys`, or `oldest`/`jql` filters out everything | `discover_sources` of each connector |
| Sync slows / stalls under load | Upstream `HTTP 429` rate limiting is retried as `RetryableError` | `SlackConnector._slack_post`, `AtlassianConnector._read_response` |
| Upstream `5xx` errors | Retried as `RetryableError`; `4xx` (non-429) are logged, and the run ends `partial` | `SlackConnector._slack_post`, `AtlassianConnector._read_response` |
| Confluence `404`/empty on valid space | `base_url` missing the `/wiki` suffix | the `base_url` setting |
| Jira returns nothing for known project | `base_url` wrongly includes `/wiki`, or `jql` override shadows `project_keys` | the `base_url` and `jql` settings; `JiraConnector._build_jql` |

## Reference

- Connector category map and type table:
  `autobot-backend/knowledge/connectors/CONNECTORS.md`
- Connector framework overview:
  `autobot-backend/knowledge/connectors/__init__.py`
- Feature flags: `autobot_shared/feature_flags.py`
- KB connector API: `autobot-backend/api/knowledge_connectors.py`
</content>
