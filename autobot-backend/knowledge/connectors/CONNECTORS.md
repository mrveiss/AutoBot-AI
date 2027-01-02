# Connector Category Reference

Issue #10539 — tool-agnostic connector category abstraction.

Skills and workflow steps can resolve connectors by **category** instead of by
a hard-coded vendor type.  `ConnectorRegistry.resolve_by_category(category)`
returns every **live** (configured + started) instance whose `connector_type`
belongs to that category.  The lookup is case-insensitive.

## Category Map

| Category | Connector types |
|---|---|
| `cloud storage` | `gdrive`, `onedrive`, `nextcloud` |
| `source control` | `gitlab`, `gitea` |
| `wiki` | `notion`, `confluence` |
| `knowledge base` | `notion`, `file_server`, `web_crawler`, `confluence` |
| `file system` | `file_server` |
| `database` | `database` |
| `web` | `web_crawler` |
| `audio` | `audio` |
| `external` | `external_adapter` |
| `chat` | `slack` |
| `issue tracker` | `jira` |

## Connector Types

| Type | File | Description |
|---|---|---|
| `gdrive` | `gdrive.py` | Google Drive API v3 |
| `onedrive` | `onedrive.py` | Microsoft OneDrive / SharePoint |
| `nextcloud` | `nextcloud.py` | Nextcloud WebDAV |
| `gitlab` | `gitlab.py` | GitLab REST API v4 |
| `gitea` | `gitlab.py` | Gitea / Forgejo REST API v1 |
| `notion` | `notion.py` | Notion databases and pages |
| `file_server` | `file_server.py` | Local / NFS / SMB mounts |
| `web_crawler` | `web_crawler.py` | Playwright-based web crawler |
| `database` | `database.py` | SQLAlchemy-backed databases |
| `audio` | `audio_connector.py` | Audio file ingestion |
| `external_adapter` | `external_adapter.py` | Subprocess / stdout-JSON adapters |
| `slack` | `slack.py` | Slack Web API channel/thread history — Issue #10538, feature-flagged (`AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS`, default off) |
| `confluence` | `confluence.py` | Atlassian Confluence REST API pages — Issue #10538, feature-flagged (`AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS`, default off) |
| `jira` | `jira.py` | Atlassian Jira REST API v3 issues + comments — Issue #10538, feature-flagged (`AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS`, default off) |

## What a sync run reports

| Outcome | Run status | `last_sync_at` |
|---|---|---|
| Every listed source was stored (also with warnings, or with sources or closed folders left out on purpose) | `success` | moves |
| A source could not be read or stored, or its work was cancelled | `partial` | stays |
| A listing was not read to its end (a refused or failed page, folder or query, or an answer that is not whole) | `partial` | stays |
| The run itself could not go on | `failed` | stays |

- What was listed before a failed page is still taken in. The next run asks for the same span again.
- A server error, a rate limit or a missing answer that outlasts the retries is a gap for that one project,
  space, channel, database or search, and the run goes on with the next. After the first such failure in a run,
  each later request of its listing is tried twice and not five times (`listing_answer` in `listing.py`).
- HTTP 200 alone is no whole answer. A page must hold its list, and a listing that says there is more must name
  a next page it did not name before; else it was not read to its end. The one rule is in `listing.py`
  (`page_fault`, `read_by_cursor`), for every connector that reads page by page.
- A record (an issue, a page, a file's details) that comes without the fields it must have, or a text of which
  a part cannot be read (Notion blocks, Slack replies, Jira comments), is not stored: the source counts as
  failed, and the text that is stored stays.
- The **Notion** connector reads the blocks of a page together with those nested in them (toggles, nested lists,
  columns, table rows), in the order of the page, down to `AUTOBOT_NOTION_BLOCK_DEPTH` levels (default 5, `1` to
  `20`; level 1 is the blocks directly under the page). Deeper blocks are left out; the log and the run's
  `warnings` name the block they are in. Sub-pages and child databases are pages of their own and are not read as part of the page. Each
  block that holds others costs one more request; Notion limits an integration to about three requests a second
  on average, and a request refused for the rate is tried again. A nested block that Notion answers with HTTP 403
  or 404 (not shared with the integration, or gone) is left out, wholly or from the refused page of results on:
  the rest of the page is stored and `warnings` says that part of what is under that block was not read, so a run with nothing else is a `success`. The page's text is then shorter than an earlier
  copy that had it. A rate limit, a server error, a timeout or a missing answer at any level stores nothing. A page stored before nested blocks were read keeps its old
  text until it is edited in Notion or a full refresh runs.
- `errors` names what was not read or not stored. `warnings` names sources that were stored although
  their metadata did not match the connector's declared schema; such a source gets its checkpoint (#24294).
  It also names the folders a listing passed over (next point). A run with warnings only is a `success`.
- The **file server** connector names each subfolder that its account may not read as a warning (#24391). Such
  a folder is often closed on purpose, and an error would keep the run `partial` for good. Files stored from it
  earlier stay. Two things follow. A file in it that changed meanwhile is not read, and once the folder is open
  again, an incremental run reads only the files that changed since the last sync: run a full refresh then.
  A folder that is skipped or excluded in the settings is not named.
- Any other error at a folder or a file, such as a share that does not answer, and a base folder that cannot be
  listed, are a listing that was not read to its end.
- A listing that is **refused for good** (no right to a folder, project or channel any more) keeps
  `last_sync_at` where it is. The error names what was refused: take it out of the connector's settings,
  or give the right back. Meanwhile what did not change is not read again: a source's mark gets another
  30 days each time it is looked up.
- A source without a version is read again after any run that ended with an error, since nothing tells
  whether it changed, also when that run did not list it. Only a run that was cut off is resumed for it.
  The start addresses of the web crawler are such sources (#24392).
- **How long a source without a version is left out:** only by the run that resumes a cut-off one, and only for
  `AUTOBOT_CONNECTOR_UNVERSIONED_MARK_SECONDS` after it was read (default 7200, 2 hours; `0` to `86400`).
  Why: without the mark the resumed run would start from zero, and with it a source that changed since is not
  read, so the mark holds no longer than a restart and the next run need. A run that resumes later reads the
  source again. A source with a version needs no such limit: a changed version is read at once.
- GitLab, Gitea and Forgejo are not asked for issues or merge requests that a project has switched off,
  or for the files of an empty repository, as far as the project's own record says so. A GitLab
  repository that is switched off is not asked for files or merge requests. When the record itself cannot
  be read, everything is asked for, and the run is `partial`: nothing says what the project has.
- A process of an external connector that ends with an error code makes the run `partial` when it stored
  something and `failed` when it stored nothing; the run's errors name the exit code. Its connection check and
  its source listing fail on an error code too. A process that is stopped because it took too long is reported
  as a timeout. What the process writes about errors is shown with credentials masked: what is shaped like
  one, and the connector's own stored values as they stand. Of `source_config` that is every value of 8
  characters or more that has a letter and something else, such as an address or a token, and of a setting named
  like a credential every value of 4 or more. A plain word, a number or a date under another name is not masked.
- Jira Cloud is listed through `/rest/api/3/search/jql`, which refuses a query without a search
  restriction. Without project keys a full run therefore asks for `updated >= "1970-01-01"`. A `jql`
  override must carry a restriction of its own.

## What an incremental run sees of older records

- **Slack** lists a message under the time it was posted. An incremental run therefore lists from
  `AUTOBOT_SLACK_LOOKBACK_DAYS` days (default 7, `0` to 365) before the last sync, and reads from that
  span only the messages that were edited or got a new reply since then. A change to a message older
  than the span, or an edit of a reply, is seen by a full refresh.
- **Jira** is asked for a span relative to the current time (`updated >= "-90m"`), because Jira reads
  a date and time in JQL in the time zone of the account that asks
  ([Atlassian, JQL fields](https://support.atlassian.com/jira-software-cloud/docs/jql-fields/)).

## Usage

```python
from knowledge.connectors import ConnectorRegistry, CATEGORY_MAP

# Resolve all configured "cloud storage" connectors:
instances = ConnectorRegistry.resolve_by_category("cloud storage")

# Inspect the full map:
print(CATEGORY_MAP)
```

Workflow steps carry the intended category in their `inputs` dict:

```python
WorkflowStep(
    task_id="kb_search",
    agent_type="librarian",
    action="Search existing knowledge base for relevant information",
    inputs={"connector_category": "knowledge base"},
)
```

The agent reads `inputs["connector_category"]` and calls
`ConnectorRegistry.resolve_by_category(...)` to obtain live connectors without
knowing which vendor is deployed.
