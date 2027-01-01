# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the GitLab and Gitea connectors share: how a listing is paged, and what a project has nothing to list of.

A refused listing is a gap (#24245). A feature that is switched off, or a repository that is empty, is not asked
for at all, and only where the project's own record says so. The fields are those of the public API references:

- GitLab, ``GET /projects/:id``: docs.gitlab.com/api/projects/ (``issues_access_level``,
  ``issues_enabled``, ``merge_requests_access_level``, ``merge_requests_enabled``, ``empty_repo``,
  ``repository_access_level``)
- Gitea and Forgejo, ``GET /repos/{owner}/{repo}``, the ``Repository`` definition of
  gitea.com/swagger.v1.json (``has_issues``, ``has_pull_requests``, ``empty``)
"""

from __future__ import annotations

import json
from typing import Any, Awaitable, Callable, Dict, List, Mapping
from urllib.parse import quote

from knowledge.connectors.listing import listing_answer, listing_cut_short, page_was_read, record_of

_Get = Callable[[str], Awaitable[Dict[str, Any]]]


def gitlab_has(project: Mapping[str, Any], feature: str) -> bool:
    """Whether *project* has ``issues``, ``merge_requests`` or ``files`` to list."""
    if feature != "issues" and project.get("repository_access_level") == "disabled":  # merge requests are of it
        return False
    if feature == "files":
        return project.get("empty_repo") is not True
    return project.get(f"{feature}_access_level") != "disabled" and project.get(f"{feature}_enabled") is not False


def gitea_has(repository: Mapping[str, Any], feature: str) -> bool:
    """Whether *repository* has ``issues``, ``pull_requests`` or ``files`` to list."""
    if feature == "files":
        return repository.get("empty") is not True
    return repository.get(f"has_{feature}") is not False


def gitlab_project(project_id: str) -> str:
    """The API path of a project. One that is named ``group/repo`` is one encoded part of it, not two."""
    return "/projects/%s" % quote(project_id, safe="%")


async def forge_record(connector: Any, get: _Get, path: str) -> Dict[str, Any]:
    """The project's own record at *path*.

    Without it nothing says what the project has, so the run has a gap: it is no success, however its listings
    end. The record is then empty, which skips nothing, and what can be listed is still taken in.
    """
    result = await listing_answer(connector, lambda: get(path))
    record = record_of(result, "id")
    if record is None:
        listing_cut_short(connector.logger, "the record of %s (HTTP %s)" % (path, result.get("status_code")))
    return record or {}


def raw_text(result: Mapping[str, Any]) -> str:
    """The text of a raw file. One that was sent as JSON was parsed on the way, and is written out again."""
    if "body_text" in result:
        return result["body_text"]
    return json.dumps(result.get("body"), ensure_ascii=False, indent=2)


async def read_every_page(connector: Any, get: _Get, path: str, page_query: str, name: str) -> List[Any]:
    """Every item of the listing at *path*, page after page until an empty one.

    A short page is not the end: a server may give fewer than were asked for. A tree answers with an object
    for each page, which is returned as it is and says itself whether there is more.
    """
    items: List[Any] = []
    separator = "&" if "?" in path else "?"
    page, before = 1, None
    while True:
        url = "%s%s%s&page=%d" % (path, separator, page_query, page)
        result = await listing_answer(connector, lambda url=url: get(url))
        what = "%s %s page %d" % (name, path, page)
        if not page_was_read(connector.logger, result, what):
            return items
        batch = result.get("body")
        if isinstance(batch, dict) and isinstance(batch.get("tree", 0), (list, type(None))):
            batch = {**batch, "tree": batch["tree"] or []}  # null: a tree without entries
        elif not isinstance(batch, list):
            listing_cut_short(connector.logger, "%s (HTTP 200 without a list)" % what)
            return items
        if not batch:
            return items
        if batch == before:
            listing_cut_short(connector.logger, "%s repeats the page before it" % what)
            return items
        if isinstance(batch, list):
            items.extend(batch)
        else:
            items.append(batch)
            if not batch.get("truncated"):
                return items
            if not batch.get("tree"):
                listing_cut_short(connector.logger, "%s is truncated and empty" % what)
                return items
        page, before = page + 1, batch
