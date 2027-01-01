# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Jira Knowledge Connector (Issue #10538)

Ingests Jira issues (with comments) into the AutoBot knowledge base so
tracker content becomes searchable via ``kb.search``.

SCAFFOLD NOTE: This connector is registered only when the
``kb_enterprise_connectors`` feature flag is enabled
(``AUTOBOT_FEATURE_KB_ENTERPRISE_CONNECTORS=true`` — see
``knowledge/connectors/__init__.py``). No credentials are hardcoded; the
values below are documentation placeholders only.

Config keys (under ``ConnectorConfig.config``):
    base_url (str): Jira site base URL, e.g.
        "https://your-domain.atlassian.net". Required.
    username (str): Atlassian account email used for basic auth. Required.
        Canonical ``BasicAuth`` field (Issue #12221) — matches
        ``auth_schema()`` below so the auth-schema validation and
        credential-store encryption path actually secures the field the
        connector reads.
    password (str): Atlassian API token, used as the HTTP Basic password.
        Required. Canonical ``BasicAuth`` field (Issue #12221).
    project_keys (list[str]): Jira project keys to sync. Required.
    jql (str): Optional JQL override; when set, replaces the
        project-key-derived query entirely.
    page_size (int): Issues per search batch. Default 50.
"""

import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from autobot_shared.auth import BasicAuth
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc, parse_utc_iso
from knowledge.connectors.atlassian_base import (
    AtlassianConnector,
    build_atlassian_source_id,
    parse_atlassian_source_id,
)
from knowledge.connectors.listing import list_by_cursor, listing_answer, read_by_cursor, record_of
from knowledge.connectors.models import (
    ChangeInfo,
    ConnectorConfig,
    ContentResult,
    SourceInfo,
)
from knowledge.connectors.registry import ConnectorRegistry

logger = get_logger(__name__)

# Issue #12659: _load_ts()/_store_ts() moved to AbstractConnector — this
# connector's Redis prefix ("connector:jira:ts:") matches the base class
# default derived from connector_type, so no override is needed.

# Jira Cloud's search (#24333). Its API reference requires a "bounded" query, one with a search restriction, and
# names ``order by key desc`` as one that is not:
# https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-search/
# A query without project keys or a span therefore gets a restriction that every issue meets.
_SEARCH_PATH = "/rest/api/3/search/jql"
_EVERY_ISSUE = 'updated >= "1970-01-01"'

_COMMENTS_PER_PAGE = 100


@ConnectorRegistry.register("jira")
class JiraConnector(AtlassianConnector):
    """Knowledge connector that pulls issues (and comments) from Jira projects.

    Each issue becomes one KB fact keyed by
    ``jira:{connector_id}:issue:{issue_key}``, with comments concatenated
    into the issue body. Change detection uses JQL ``updated >=`` filtering
    plus a Redis-cached ``updated`` timestamp per issue.
    """

    connector_type = "jira"
    vendor_name = "Jira"
    # Issue #4421: needs an Atlassian API token — tier 2 (credentialed).
    tier = 2
    max_concurrency = 4
    __plain_config_fields__ = frozenset({"project_keys"})  # a list of names, not a credential (#22629)

    @classmethod
    def auth_schema(cls) -> type:
        """Jira Cloud uses HTTP Basic auth (email + API token) — Issue #8145."""
        return BasicAuth

    @classmethod
    def output_schema(cls) -> Dict[str, Any]:
        """Return JSONSchema for ContentResult.metadata (Issue #8147)."""
        return {
            "type": "object",
            "required": ["jira_issue_key", "jira_project_key"],
            "properties": {
                "jira_issue_key": {"type": "string", "description": "Jira issue key, e.g. ABC-123"},
                "jira_project_key": {"type": "string", "description": "Jira project key"},
                "jira_summary": {"type": "string", "description": "Issue summary/title"},
                "jira_status": {"type": "string", "description": "Current workflow status"},
                "jira_url": {"type": "string", "description": "Web URL to the issue"},
                "updated": {"type": "string", "description": "ISO-8601 last-updated timestamp"},
                "comment_count": {"type": "integer", "description": "Number of comments included"},
            },
        }

    def __init__(self, config: ConnectorConfig) -> None:
        super().__init__(config)
        cfg = config.config
        self._project_keys: List[str] = cfg.get("project_keys", [])
        self._jql_override: str = cfg.get("jql", "")
        self._page_size: int = int(cfg.get("page_size", 50))

    # ------------------------------------------------------------------
    # AbstractConnector interface
    # ------------------------------------------------------------------

    async def test_connection(self) -> bool:
        """Verify credentials via ``/rest/api/3/myself``."""
        result = await self._get("/rest/api/3/myself")
        healthy = result.get("status_code") == 200
        if not healthy:
            self.logger.warning("Jira test_connection failed: HTTP %s", result.get("status_code"))
        return healthy

    async def discover_sources(self) -> List[SourceInfo]:
        """Return a SourceInfo for every issue matching the configured JQL."""
        issues = await self._search(self._build_jql())
        return [_issue_to_source_info(self.config.connector_id, issue) for issue in issues]

    async def fetch_content(self, source_id: str) -> Optional[ContentResult]:
        """Fetch issue fields and comments for the Jira issue in *source_id*."""
        issue_key = _parse_issue_key(source_id)
        if issue_key is None:
            self.logger.error("Malformed Jira source_id: %s", source_id)
            return None

        result = await self._get("/rest/api/3/issue/%s" % issue_key)
        issue = record_of(result, "fields.summary", "fields.updated")
        if issue is None:  # a part would replace the issue's whole text (#24245)
            self.logger.error("Failed to fetch Jira issue %s: HTTP %s", issue_key, result.get("status_code"))
            return None

        fields = issue["fields"]
        comments = await self._comments(issue_key, fields.get("comment") or {})
        if comments is None:
            return None
        text = _issue_to_text(issue_key, fields, comments)

        updated = fields["updated"]
        if updated:
            await self._store_ts(issue_key, updated)

        return ContentResult(
            source_id=source_id,
            content=text,
            content_type="text/plain",
            metadata={
                "jira_issue_key": issue_key,
                "jira_project_key": fields.get("project", {}).get("key", ""),
                "jira_summary": fields.get("summary", ""),
                "jira_status": fields.get("status", {}).get("name", ""),
                "jira_url": "%s/browse/%s" % (self._base_url, issue_key),
                "updated": updated,
                "comment_count": len(comments),
                "connector_type": self.connector_type,
            },
        )

    async def detect_changes(self, since: Optional[datetime] = None) -> List[ChangeInfo]:
        """Return ChangeInfo for issues created/updated since *since*."""
        jql = self._build_jql(since=since)
        issues = await self._search(jql)
        changes: List[ChangeInfo] = []
        for issue in issues:
            issue_key = issue.get("key", "")
            updated = issue.get("fields", {}).get("updated", "")
            change = await self._classify_change(issue_key, updated, since)
            if change:
                changes.append(change)
        return changes

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_jql(self, since: Optional[datetime] = None) -> str:
        """Build the JQL query for discovery/change-detection searches.

        Jira reads a date and time in JQL in the time zone of the account that asks, and a span such as
        ``"-90m"`` relative to the current time (Atlassian, "JQL fields", field Updated:
        support.atlassian.com/jira-software-cloud/docs/jql-fields/). So *since* is sent as a span,
        which needs no zone (#24246). The span is measured on this host's clock alone.
        """
        if self._jql_override:
            return self._jql_override
        keys = ",".join(self._project_keys)
        clauses = ["project in (%s)" % keys] if keys else []
        if since is not None:
            clauses.append('updated >= "-%dm"' % _minutes_back(since))
        jql = " AND ".join(clauses) or _EVERY_ISSUE
        return jql if keys else "%s order by updated desc" % jql  # order by comes last (#24245)

    async def _classify_change(self, issue_key: str, updated: str, since: Optional[datetime]) -> Optional[ChangeInfo]:
        """Return ChangeInfo when the issue is new or newer than its stored checkpoint."""
        if since is None:
            return ChangeInfo(
                source_id=_build_source_id(self.config.connector_id, issue_key),
                change_type="added",
                timestamp=now_utc(),
                details={"issue_key": issue_key, "updated": updated},
                version=updated,
            )

        stored = await self._load_ts(issue_key)
        if stored is None or updated > stored:
            change_type = "added" if stored is None else "modified"
            return ChangeInfo(
                source_id=_build_source_id(self.config.connector_id, issue_key),
                change_type=change_type,
                timestamp=now_utc(),
                details={"issue_key": issue_key, "updated": updated},
                version=updated,
            )
        return None

    async def _comments(self, issue_key: str, answered: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
        """Every comment; None when they cannot all be read. *answered* came with the issue and may hold a part."""
        listed, known = answered.get("comments") or [], int(answered.get("total") or 0)
        if len(listed) >= known:
            return listed

        async def _ask(start: Any) -> Dict[str, Any]:
            path = "/rest/api/3/issue/%s/comment?startAt=%d&maxResults=%d"
            return await self.fetch_with_retry(lambda: self._get(path % (issue_key, start or 0, _COMMENTS_PER_PAGE)))

        def _next_start(body: Any, start: Any) -> Any:
            read = (start or 0) + len(body["comments"])
            if read >= int(body.get("total") or known):  # a page without a total: the issue's own count
                return None
            return read if body["comments"] else ""

        comments, fault = await read_by_cursor(_ask, "comments", _next_start)
        if fault:
            self.logger.error("Failed to read every comment of Jira issue %s: %s", issue_key, fault)
            return None
        return comments

    async def _search(self, jql: str) -> List[Dict[str, Any]]:
        """Run a JQL search, page after page by ``nextPageToken``."""
        scope = "projects %s" % ", ".join(self._project_keys) if self._project_keys else "every project"

        async def _ask(token: Any) -> Dict[str, Any]:
            payload = {
                "jql": jql,
                "maxResults": self._page_size,
                "fields": ["summary", "status", "project", "updated", "comment"],
            }
            if token:
                payload["nextPageToken"] = token
            return await listing_answer(self, lambda: self._post(_SEARCH_PATH, payload))

        def _next_token(body: Any, _token: Any) -> Any:
            if body.get("isLast"):
                return None
            # Without a token the search is over, unless the answer says in so many words that it is not.
            return body.get("nextPageToken") or ("" if body.get("isLast") is False else None)

        return await list_by_cursor(self.logger, "Jira search of %s" % scope, _ask, "issues", _next_token)

    async def _post(self, path: str, json_data: Dict[str, Any]) -> Dict[str, Any]:
        return await self._request("POST", path, json_data=json_data)


# ---------------------------------------------------------------------------
# Module-level helpers (no state)
# ---------------------------------------------------------------------------


def _minutes_back(since: datetime) -> int:
    """Whole minutes from *since* to now, rounded up, with one to spare. A time without a zone is UTC."""
    aware = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
    return max(math.ceil((now_utc() - aware).total_seconds() / 60), 0) + 1


def _build_source_id(connector_id: str, issue_key: str) -> str:
    return build_atlassian_source_id("jira", connector_id, "issue", issue_key)


def _parse_issue_key(source_id: str) -> Optional[str]:
    # Format: jira:{connector_id}:issue:{issue_key}
    return parse_atlassian_source_id("issue", source_id)


def _issue_to_source_info(connector_id: str, issue: Dict[str, Any]) -> SourceInfo:
    issue_key = issue.get("key", "")
    fields = issue.get("fields", {})
    updated_raw = fields.get("updated", "")
    try:
        last_modified = parse_utc_iso(updated_raw)
    except (ValueError, AttributeError):
        last_modified = now_utc()
    return SourceInfo(
        source_id=_build_source_id(connector_id, issue_key),
        name=fields.get("summary", ""),
        path="",
        content_type="text/plain",
        size_bytes=0,
        last_modified=last_modified,
        metadata={
            "project_key": fields.get("project", {}).get("key", ""),
            "issue_key": issue_key,
            "updated": updated_raw,
        },
    )


def _issue_to_text(issue_key: str, fields: Dict[str, Any], comments: List[Dict[str, Any]]) -> str:
    parts = [
        "Issue %s: %s" % (issue_key, fields.get("summary", "")),
        "Status: %s" % fields.get("status", {}).get("name", ""),
        "Project: %s" % fields.get("project", {}).get("key", ""),
        "Updated: %s" % fields.get("updated", ""),
    ]
    description = _adf_to_text(fields.get("description"))
    if description.strip():
        parts.append("")
        parts.append(description.strip())
    for comment in comments:
        body = _adf_to_text(comment.get("body"))
        if body.strip():
            author = comment.get("author", {}).get("displayName", "unknown")
            parts.append("")
            parts.append("Comment by %s: %s" % (author, body.strip()))
    return "\n".join(parts)


def _adf_to_text(node: Any) -> str:
    """Extract plain text from a Jira Atlassian Document Format (ADF) node.

    Falls back to str() for legacy plain-text description/comment bodies.
    """
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return str(node)

    parts: List[str] = []
    if node.get("type") == "text":
        parts.append(node.get("text", ""))
    for child in node.get("content", []) or []:
        parts.append(_adf_to_text(child))
    return " ".join(p for p in parts if p)


__all__ = ["JiraConnector"]
