# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss

"""Version Control System integrations for GitLab and Bitbucket."""

from typing import Any, Dict, List, Optional, Tuple

import aiohttp

from autobot_shared.http_client import basic_auth_header, get_http_client
from autobot_shared.logging_manager import get_logger
from autobot_shared.time_utils import now_utc
from integrations.base import (
    BaseIntegration,
    IntegrationAction,
    IntegrationConfig,
    IntegrationHealth,
    IntegrationStatus,
)
from knowledge.connectors.egress import VENDOR_API_EGRESS, instance_host_egress

logger = get_logger(__name__)


class GitLabIntegration(BaseIntegration):
    """GitLab API integration for version control operations."""

    def __init__(self, config: IntegrationConfig):
        """Initialize GitLab integration.

        Args:
            config: Integration configuration with api_key as Private-Token
        """
        super().__init__(config)
        self.base_url = config.base_url or "https://gitlab.com/api/v4"
        self.headers = {"Private-Token": config.api_key}

    async def test_connection(self) -> IntegrationHealth:
        """Test GitLab API connection.

        Returns:
            IntegrationHealth with connection status
        """
        try:
            async with get_http_client().tracked_request(
                "GET",
                f"{self.base_url}/user",
                headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=10),
                suppress_error_log=True,
                guard_egress=instance_host_egress(),
            ) as response:
                if response.status == 200:
                    user_data = await response.json()
                    return IntegrationHealth(
                        status=IntegrationStatus.HEALTHY,
                        message=f"Connected as {user_data.get('username')}",
                        last_checked=now_utc(),
                    )
                return IntegrationHealth(
                    status=IntegrationStatus.UNHEALTHY,
                    message=f"API returned status {response.status}",
                    last_checked=now_utc(),
                )
        except Exception as e:
            logger.error("GitLab connection test failed: %s", str(e))
            return IntegrationHealth(
                status=IntegrationStatus.UNHEALTHY,
                message="Connection failed",
                last_checked=now_utc(),
            )

    def get_available_actions(self) -> List[IntegrationAction]:
        """Get list of available GitLab actions.

        Returns:
            List of IntegrationAction objects
        """
        return [
            IntegrationAction(
                name="list_projects",
                description="List accessible GitLab projects",
                parameters={"search": "string", "visibility": "string"},
            ),
            IntegrationAction(
                name="list_merge_requests",
                description="List merge requests for a project",
                parameters={"project_id": "integer", "state": "string"},
            ),
            IntegrationAction(
                name="list_branches",
                description="List branches for a project",
                parameters={"project_id": "integer", "search": "string"},
            ),
            IntegrationAction(
                name="get_commit_info",
                description="Get detailed commit information",
                parameters={"project_id": "integer", "commit_sha": "string"},
            ),
            IntegrationAction(
                name="compare_branches",
                description="Compare two branches",
                parameters={
                    "project_id": "integer",
                    "from_branch": "string",
                    "to_branch": "string",
                },
            ),
        ]

    async def execute_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a GitLab action.

        Args:
            action: Action ID to execute
            params: Action parameters

        Returns:
            Action result data
        """
        action_map = {
            "list_projects": self._list_projects,
            "list_merge_requests": self._list_merge_requests,
            "list_branches": self._list_branches,
            "get_commit_info": self._get_commit_info,
            "compare_branches": self._compare_branches,
        }

        if action not in action_map:
            return {"error": f"Unknown action: {action}"}
        return await action_map[action](params)

    async def _list_projects(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List accessible GitLab projects.

        Args:
            params: Optional search and visibility filters

        Returns:
            Dictionary with projects list
        """
        query_params = {}
        if "search" in params:
            query_params["search"] = params["search"]
        if "visibility" in params:
            query_params["visibility"] = params["visibility"]

        projects = await get_http_client().get_json(
            f"{self.base_url}/projects",
            headers=self.headers,
            params=query_params,
            timeout=aiohttp.ClientTimeout(total=30),
            guard_egress=instance_host_egress(),
        )
        return {"projects": projects, "count": len(projects)}

    async def _list_merge_requests(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List merge requests for a project.

        Args:
            params: Project ID and optional filters

        Returns:
            Dictionary with merge requests list
        """
        project_id = params["project_id"]
        query_params = {
            "state": params.get("state", "opened"),
            "scope": params.get("scope", "all"),
        }

        url = f"{self.base_url}/projects/{project_id}/merge_requests"
        merge_requests = await get_http_client().get_json(
            url,
            headers=self.headers,
            params=query_params,
            timeout=aiohttp.ClientTimeout(total=30),
            guard_egress=instance_host_egress(),
        )
        return {"merge_requests": merge_requests, "count": len(merge_requests)}

    async def _list_branches(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List branches for a project.

        Args:
            params: Project ID and optional search filter

        Returns:
            Dictionary with branches list
        """
        project_id = params["project_id"]
        query_params = {}
        if "search" in params:
            query_params["search"] = params["search"]

        url = f"{self.base_url}/projects/{project_id}/repository/branches"
        branches = await get_http_client().get_json(
            url,
            headers=self.headers,
            params=query_params,
            timeout=aiohttp.ClientTimeout(total=30),
            guard_egress=instance_host_egress(),
        )
        return {"branches": branches, "count": len(branches)}

    async def _get_commit_info(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get detailed commit information.

        Args:
            params: Project ID and commit SHA

        Returns:
            Dictionary with commit details
        """
        project_id = params["project_id"]
        commit_sha = params["commit_sha"]

        url = f"{self.base_url}/projects/{project_id}" f"/repository/commits/{commit_sha}"
        commit = await get_http_client().get_json(
            url, headers=self.headers, timeout=aiohttp.ClientTimeout(total=30), guard_egress=instance_host_egress()
        )
        return {"commit": commit}

    async def _compare_branches(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Compare two branches.

        Args:
            params: Project ID, from_branch, and to_branch

        Returns:
            Dictionary with comparison data
        """
        project_id = params["project_id"]
        query_params = {"from": params["from_branch"], "to": params["to_branch"]}

        url = f"{self.base_url}/projects/{project_id}/repository/compare"
        comparison = await get_http_client().get_json(
            url,
            headers=self.headers,
            params=query_params,
            timeout=aiohttp.ClientTimeout(total=30),
            guard_egress=instance_host_egress(),
        )
        return {"comparison": comparison}


class BitbucketIntegration(BaseIntegration):
    """Bitbucket API integration for version control operations."""

    def __init__(self, config: IntegrationConfig):
        """Initialize Bitbucket integration.

        Args:
            config: Integration configuration with credentials
        """
        super().__init__(config)
        self.base_url = config.base_url or "https://api.bitbucket.org/2.0"
        self.workspace = config.extra.get("workspace")
        self._setup_auth(config)

    def _setup_auth(self, config: IntegrationConfig) -> None:
        """Setup authentication headers.

        Args:
            config: Integration configuration

        Helper for __init__ (Issue #61).
        """
        auth_type = config.extra.get("auth_type", "app_password")
        self.basic_login: Optional[Tuple[str, str]] = None
        if auth_type == "bearer":
            self.headers = {"Authorization": f"Bearer {config.api_key}"}
        else:
            if config.api_key is None:
                raise ValueError("None is not allowed as password value")
            self.headers = {}
            self.basic_login = (config.username or "", config.api_key)

    def _request_kwargs(self, timeout: int) -> Dict[str, Any]:
        """Build the per-request kwargs shared by every Bitbucket call.

        Args:
            timeout: Total request timeout in seconds

        Returns:
            Request kwargs: headers (with the credential) and timeout
        """
        headers = self.headers
        if self.basic_login:  # encoded per request, so a credential that cannot be sent fails the request
            headers = {"Authorization": basic_auth_header(*self.basic_login)}
        return {"headers": headers, "timeout": timeout}

    async def test_connection(self) -> IntegrationHealth:
        """Test Bitbucket API connection.

        Returns:
            IntegrationHealth with connection status
        """
        try:
            kwargs = self._request_kwargs(timeout=10)
            async with get_http_client().tracked_request(
                "GET", f"{self.base_url}/user", suppress_error_log=True, **kwargs, guard_egress=VENDOR_API_EGRESS
            ) as response:
                if response.status == 200:
                    user_data = await response.json()
                    return IntegrationHealth(
                        status=IntegrationStatus.HEALTHY,
                        message=(f"Connected as {user_data.get('username')}"),
                        last_checked=now_utc(),
                    )
                return IntegrationHealth(
                    status=IntegrationStatus.UNHEALTHY,
                    message=f"API returned status {response.status}",
                    last_checked=now_utc(),
                )
        except Exception as e:
            logger.error("Bitbucket connection test failed: %s", str(e))
            return IntegrationHealth(
                status=IntegrationStatus.UNHEALTHY,
                message="Connection failed",
                last_checked=now_utc(),
            )

    def get_available_actions(self) -> List[IntegrationAction]:
        """Get list of available Bitbucket actions.

        Returns:
            List of IntegrationAction objects
        """
        return [
            IntegrationAction(
                name="list_repositories",
                description="List repositories in workspace",
                parameters={"workspace": "string"},
            ),
            IntegrationAction(
                name="list_pull_requests",
                description="List pull requests for a repository",
                parameters={"repo_slug": "string", "state": "string"},
            ),
            IntegrationAction(
                name="list_branches",
                description="List branches for a repository",
                parameters={"repo_slug": "string", "workspace": "string"},
            ),
            IntegrationAction(
                name="get_commit_info",
                description="Get detailed commit information",
                parameters={"repo_slug": "string", "commit_hash": "string"},
            ),
        ]

    async def execute_action(self, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """Execute a Bitbucket action.

        Args:
            action: Action ID to execute
            params: Action parameters

        Returns:
            Action result data
        """
        action_map = {
            "list_repositories": self._list_repositories,
            "list_pull_requests": self._list_pull_requests,
            "list_branches": self._list_branches,
            "get_commit_info": self._get_commit_info,
        }

        if action not in action_map:
            return {"error": f"Unknown action: {action}"}
        return await action_map[action](params)

    async def _list_repositories(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List repositories in workspace.

        Args:
            params: Optional workspace override

        Returns:
            Dictionary with repositories list
        """
        workspace = params.get("workspace", self.workspace)
        if not workspace:
            raise ValueError("Workspace is required")

        url = f"{self.base_url}/repositories/{workspace}"
        data = await get_http_client().get_json(url, **self._request_kwargs(timeout=30), guard_egress=VENDOR_API_EGRESS)
        return {
            "repositories": data.get("values", []),
            "count": len(data.get("values", [])),
        }

    async def _list_pull_requests(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List pull requests for a repository.

        Args:
            params: Repository slug and optional filters

        Returns:
            Dictionary with pull requests list
        """
        workspace = params.get("workspace", self.workspace)
        if not workspace:
            raise ValueError("Workspace is required")

        repo_slug = params["repo_slug"]
        state = params.get("state", "OPEN")

        url = f"{self.base_url}/repositories/{workspace}/" f"{repo_slug}/pullrequests"
        kwargs = self._request_kwargs(timeout=30)
        kwargs["params"] = {"state": state}

        data = await get_http_client().get_json(url, **kwargs, guard_egress=VENDOR_API_EGRESS)
        return {
            "pull_requests": data.get("values", []),
            "count": len(data.get("values", [])),
        }

    async def _list_branches(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """List branches for a repository.

        Args:
            params: Repository slug and optional workspace

        Returns:
            Dictionary with branches list
        """
        workspace = params.get("workspace", self.workspace)
        if not workspace:
            raise ValueError("Workspace is required")

        repo_slug = params["repo_slug"]

        url = f"{self.base_url}/repositories/{workspace}/" f"{repo_slug}/refs/branches"
        data = await get_http_client().get_json(url, **self._request_kwargs(timeout=30), guard_egress=VENDOR_API_EGRESS)
        return {
            "branches": data.get("values", []),
            "count": len(data.get("values", [])),
        }

    async def _get_commit_info(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Get detailed commit information.

        Args:
            params: Repository slug and commit hash

        Returns:
            Dictionary with commit details
        """
        workspace = params.get("workspace", self.workspace)
        if not workspace:
            raise ValueError("Workspace is required")

        repo_slug = params["repo_slug"]
        commit_hash = params["commit_hash"]

        url = f"{self.base_url}/repositories/{workspace}/" f"{repo_slug}/commit/{commit_hash}"
        commit = await get_http_client().get_json(
            url, **self._request_kwargs(timeout=30), guard_egress=VENDOR_API_EGRESS
        )
        return {"commit": commit}
