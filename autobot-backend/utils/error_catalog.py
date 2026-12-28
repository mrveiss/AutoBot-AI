# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Error Catalog Loader

Provides centralized error message retrieval from config/error_messages.yaml
with caching, validation, and integration with error_boundaries.py
"""

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

import yaml

from autobot_shared.error_boundaries import ErrorCategory
from autobot_shared.logging_manager import get_logger
from autobot_shared.paths import ProjectRootUndeterminable, infrastructure_dir, project_root
from autobot_shared.singleton_factory import lazy_singleton
from constants.path_constants import PATH

logger = get_logger(__name__)

# Issue #380: Module-level frozenset for metadata field filtering
_METADATA_FIELDS = frozenset({"version", "last_updated"})

# Issue #912: Builtin fallback — used when error_messages.yaml is not found on the VM.
# Mirrors static/error_messages.yaml, the one tracked copy; error_catalog_parity_18556_test.py enforces it.
_BUILTIN_FALLBACK_ERRORS: dict = {
    # AUTH errors
    "AUTH_0001": {
        "category": "authentication",
        "message": "Invalid or expired session",
        "status_code": 401,
        "retry": False,
        "details": "User session has expired or is invalid",
    },
    "AUTH_0002": {
        "category": "authentication",
        "message": "Authentication required",
        "status_code": 401,
        "retry": False,
        "details": "This endpoint requires authentication",
    },
    "AUTH_0003": {
        "category": "authorization",
        "message": "Insufficient permissions",
        "status_code": 403,
        "retry": False,
        "details": "User does not have required permissions",
    },
    "AUTH_0004": {
        "category": "authentication",
        "message": "Invalid credentials",
        "status_code": 401,
        "retry": False,
        "details": "Username or password is incorrect",
    },
    # API errors
    "API_0001": {
        "category": "validation",
        "message": "Invalid request parameters",
        "status_code": 400,
        "retry": False,
        "details": "Check request body and parameters",
    },
    "API_0002": {
        "category": "not_found",
        "message": "Endpoint not found",
        "status_code": 404,
        "retry": False,
        "details": "The requested API endpoint does not exist",
    },
    "API_0003": {
        "category": "server_error",
        "message": "Internal server error",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "An unexpected error occurred",
    },
    "API_0004": {
        "category": "rate_limit",
        "message": "Rate limit exceeded",
        "status_code": 429,
        "retry": True,
        "retry_after": 60,
        "details": "Too many requests from this client",
    },
    "API_0005": {
        "category": "service_unavailable",
        "message": "Service temporarily unavailable",
        "status_code": 503,
        "retry": True,
        "retry_after": 30,
        "details": "Service is under maintenance or overloaded",
    },
    # KB errors
    "KB_0001": {
        "category": "server_error",
        "message": "Failed to initialize knowledge base",
        "status_code": 500,
        "retry": True,
        "retry_after": 30,
        "details": "Check Redis connection and ChromaDB availability",
    },
    "KB_0002": {
        "category": "not_found",
        "message": "Knowledge base fact not found",
        "status_code": 404,
        "retry": False,
        "details": "The requested fact ID does not exist",
    },
    "KB_0003": {
        "category": "server_error",
        "message": "Failed to add fact to knowledge base",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Error during fact vectorization or storage",
    },
    "KB_0004": {
        "category": "server_error",
        "message": "Failed to search knowledge base",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Vector search operation failed",
    },
    "KB_0005": {
        "category": "server_error",
        "message": "Failed to delete fact from knowledge base",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Could not remove fact from vector store",
    },
    "KB_0006": {
        "category": "validation",
        "message": "Invalid fact content or metadata",
        "status_code": 400,
        "retry": False,
        "details": "Fact content must be non-empty string",
    },
    "KB_0007": {
        "category": "server_error",
        "message": "ChromaDB connection failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 10,
        "details": "Cannot connect to vector database",
    },
    "KB_0008": {
        "category": "server_error",
        "message": "Embedding generation failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Ollama embedding service unavailable",
    },
    # LLM errors
    "LLM_0001": {
        "category": "service_unavailable",
        "message": "LLM service unavailable",
        "status_code": 503,
        "retry": True,
        "retry_after": 10,
        "details": "Ollama service is not responding",
    },
    "LLM_0002": {
        "category": "external_service",
        "message": "LLM request timeout",
        "status_code": 504,
        "retry": True,
        "retry_after": 5,
        "details": "LLM took too long to respond",
    },
    "LLM_0003": {
        "category": "validation",
        "message": "Invalid prompt or parameters",
        "status_code": 400,
        "retry": False,
        "details": "Check prompt format and model parameters",
    },
    "LLM_0004": {
        "category": "rate_limit",
        "message": "LLM rate limit exceeded",
        "status_code": 429,
        "retry": True,
        "retry_after": 60,
        "details": "Too many requests to LLM service",
    },
    "LLM_0005": {
        "category": "server_error",
        "message": "LLM generation failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Error during text generation",
    },
    "LLM_0006": {
        "category": "not_found",
        "message": "LLM model not found",
        "status_code": 404,
        "retry": False,
        "details": "The requested model is not available",
    },
    # CHAT errors
    "CHAT_0001": {
        "category": "server_error",
        "message": "Failed to initialize chat workflow",
        "status_code": 500,
        "retry": True,
        "retry_after": 10,
        "details": "Could not initialize chat session",
    },
    "CHAT_0002": {
        "category": "not_found",
        "message": "Chat session not found",
        "status_code": 404,
        "retry": False,
        "details": "The requested session ID does not exist",
    },
    "CHAT_0003": {
        "category": "server_error",
        "message": "Failed to process chat message",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Error during message processing",
    },
    "CHAT_0004": {
        "category": "server_error",
        "message": "Failed to load conversation history",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Could not retrieve conversation from Redis",
    },
    "CHAT_0005": {
        "category": "server_error",
        "message": "Failed to save conversation history",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Could not persist conversation to Redis",
    },
    "CHAT_0006": {
        "category": "validation",
        "message": "Invalid message format",
        "status_code": 400,
        "retry": False,
        "details": "Message must be non-empty string",
    },
    # DB errors
    "DB_0001": {
        "category": "database",
        "message": "Redis connection failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 10,
        "details": "Cannot connect to Redis server",
    },
    "DB_0002": {
        "category": "database",
        "message": "Database operation timeout",
        "status_code": 504,
        "retry": True,
        "retry_after": 5,
        "details": "Database operation took too long",
    },
    "DB_0003": {
        "category": "database",
        "message": "Database query failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Error executing database query",
    },
    "DB_0004": {
        "category": "conflict",
        "message": "Duplicate key violation",
        "status_code": 409,
        "retry": False,
        "details": "Record with this key already exists",
    },
    # MEM errors
    "MEM_0001": {
        "category": "server_error",
        "message": "Failed to initialize memory graph",
        "status_code": 500,
        "retry": True,
        "retry_after": 10,
        "details": "Could not initialize memory graph connections",
    },
    "MEM_0002": {
        "category": "server_error",
        "message": "Failed to create entity",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Could not create memory graph entity",
    },
    "MEM_0003": {
        "category": "not_found",
        "message": "Entity not found",
        "status_code": 404,
        "retry": False,
        "details": "The requested entity does not exist",
    },
    "MEM_0004": {
        "category": "server_error",
        "message": "Failed to create relationship",
        "status_code": 500,
        "retry": True,
        "retry_after": 5,
        "details": "Could not create entity relationship",
    },
    "MEM_0005": {
        "category": "validation",
        "message": "Invalid entity type",
        "status_code": 400,
        "retry": False,
        "details": "Entity type must be one of the supported types",
    },
    # SYS errors
    "SYS_0001": {
        "category": "system",
        "message": "System initialization failed",
        "status_code": 500,
        "retry": True,
        "retry_after": 30,
        "details": "Critical system component failed to initialize",
    },
    "SYS_0002": {
        "category": "system",
        "message": "Configuration error",
        "status_code": 500,
        "retry": False,
        "details": "Invalid or missing configuration",
    },
    "SYS_0003": {
        "category": "system",
        "message": "Resource exhausted",
        "status_code": 503,
        "retry": True,
        "retry_after": 60,
        "details": "System resources (memory/CPU) exhausted",
    },
    "SYS_0004": {
        "category": "system",
        "message": "Dependency unavailable",
        "status_code": 503,
        "retry": True,
        "retry_after": 20,
        "details": "Required system dependency is unavailable",
    },
}


def _parse_error_category(category_str: str, error_code: str) -> ErrorCategory:
    """Parse error category string to enum. (Issue #315 - extracted)"""
    try:
        return ErrorCategory(category_str)
    except ValueError:
        logger.warning(f"Invalid category '{category_str}' for {error_code}, " f"defaulting to SERVER_ERROR")
        return ErrorCategory.SERVER_ERROR


def _parse_single_error(error_code: str, error_data: dict) -> Optional["ErrorDefinition"]:
    """Parse single error definition from catalog data. (Issue #315 - extracted)"""
    required_keys = ("category", "message", "status_code", "retry")
    if not all(key in error_data for key in required_keys):
        logger.warning("Skipping incomplete error definition: %s", error_code)
        return None

    try:
        category = _parse_error_category(error_data["category"], error_code)
        return ErrorDefinition(
            code=error_code,
            category=category,
            message=error_data["message"],
            status_code=error_data["status_code"],
            retry=error_data["retry"],
            retry_after=error_data.get("retry_after"),
            details=error_data.get("details"),
        )
    except Exception as e:
        logger.warning("Failed to parse error %s: %s", error_code, e, exc_info=True)
        return None


@dataclass
class ErrorDefinition:
    """Structured error definition from catalog"""

    code: str
    category: ErrorCategory
    message: str
    status_code: int
    retry: bool
    retry_after: int | None = None
    details: str | None = None

    def to_dict(self) -> dict:
        """Convert to dictionary for API responses"""
        return {
            "code": self.code,
            "category": self.category.value,
            "message": self.message,
            "status_code": self.status_code,
            "retry": self.retry,
            "retry_after": self.retry_after,
            "details": self.details,
        }


# #12969: the catalog in use, as a value something can read. `load_catalog`
# used to return True whether it had loaded the deployed YAML or silently
# substituted the built-ins, so no caller could tell the two apart.
CATALOG_FILENAME = "error_messages.yaml"
SOURCE_UNLOADED = "unloaded"
SOURCE_YAML = "yaml"
SOURCE_BUILTIN_FALLBACK = "builtin-fallback"


class ErrorCatalog:
    """
    Singleton error catalog loader with caching and validation

    Usage:
        catalog = get_error_catalog_instance()
        error = catalog.get_error("KB_0001")
        if error:
            logger.info("%s - Retry: %s", error.message, error.retry)
    """

    _initialized: bool = False
    _load_lock = threading.RLock()  # #20894: one first load, however many threads reach it together

    def __init__(self):
        """Initialize error catalog (use get_error_catalog_instance() instead)"""
        self._catalog: Dict[str, ErrorDefinition] = {}
        self._raw_data: dict | None = None
        self._catalog_path: Path | None = None
        # #12969: which catalog is in use and where it was looked for; the health probe reads both, so
        # "the deployed catalog is not being used" is observable rather than a log line nobody read.
        self.source: str = SOURCE_UNLOADED
        self.searched_paths: list[Path] = []

    def _candidate_paths(self) -> list[Path]:
        """Every location the deployed catalog could occupy, in priority order.

        Two anchors for each, deduplicated. ``PATH.PROJECT_ROOT`` is ``Path(autobot_shared/__file__).parent.parent``:
        the repo root in a checkout, something else wherever ``autobot_shared`` sits beside the backend rather
        than above it. On the deployed layout ``PATH.STATIC_DIR`` then named a directory that does not exist, so the
        loader reported "not found" about a file that was there, 9794 bytes, written thirteen minutes earlier (#12969).
        Anchoring the second candidate on THIS module's own location reaches the backend's static dir in any layout
        that keeps ``utils/`` beside ``static/`` -- every layout, because they ship together.
        ``PATH.CONFIG_DIR`` said ``infrastructure/shared/config`` while the directory here is
        ``autobot-infrastructure/shared/config``, so that candidate never resolved; #14892 corrected the constant.
        The explicit spellings stay: this loader must not depend on it (#20578: ``infrastructure_dir()`` is
        code_source's copy, never the stale one beside the install), and a deployed layout may use ``infrastructure/``.
        The root is ``project_root()``, not this file's depth (#18101); with none, the root-relative candidates are
        skipped and ``AUTOBOT_CODE_SOURCE``'s infrastructure candidate is still tried.
        """
        candidates = [
            PATH.STATIC_DIR / CATALOG_FILENAME,
            Path(__file__).resolve().parent.parent / "static" / CATALOG_FILENAME,
            PATH.CONFIG_DIR / CATALOG_FILENAME,
        ]
        root: Path | None = None
        try:
            root = project_root()
        except ProjectRootUndeterminable as exc:
            logger.warning("error catalog: no project root, so root-relative candidates are skipped: %s", exc)
        try:  # AUTOBOT_CODE_SOURCE names this directory without a root; without both, the candidate is dropped
            candidates.append(infrastructure_dir(fallback_root=root) / "shared" / "config" / CATALOG_FILENAME)  # #20578
        except ProjectRootUndeterminable as exc:
            logger.debug("error catalog: no AUTOBOT_CODE_SOURCE either, infrastructure candidate dropped: %s", exc)
        candidates += [root / "infrastructure" / "shared" / "config" / CATALOG_FILENAME] if root else []
        return list(dict.fromkeys(candidates))  # first occurrence wins, order kept

    def _resolve_catalog_path(self) -> Path | None:
        """First candidate that exists, recording every path searched.

        Helper for load_catalog (Issue #912, #12969).
        """
        self.searched_paths = self._candidate_paths()
        for candidate in self.searched_paths:
            if candidate.exists():
                return candidate
        return None

    def _load_builtin_fallback(self) -> None:
        """Populate catalog from hardcoded fallback when YAML is unavailable.

        Helper for load_catalog (Issue #912).
        """
        self._catalog.clear()
        for error_code, data in _BUILTIN_FALLBACK_ERRORS.items():
            category = _parse_error_category(data["category"], error_code)
            self._catalog[error_code] = ErrorDefinition(
                code=error_code,
                category=category,
                message=data["message"],
                status_code=data["status_code"],
                retry=data["retry"],
                retry_after=data.get("retry_after"),
                details=data.get("details"),
            )
        self.source = SOURCE_BUILTIN_FALLBACK  # before the flag: the unlocked fast path reads `source` on seeing it
        self._initialized = True
        # #12969: "not found" without saying WHERE it looked is why this sat
        # unexamined in two separate log sweeps. ERROR, not WARNING: the
        # deployed catalog being present and unread is a misconfiguration, and
        # every edit to it is silently a no-op until someone notices.
        logger.error(
            "Error catalog YAML not found; using built-in fallback (%d errors). Searched, in order: %s",
            len(self._catalog),
            ", ".join(str(path) for path in self.searched_paths) or "no path at all — the resolver never ran",
        )

    def load_catalog(self, catalog_path: Path | None = None) -> bool:
        """
        Load error catalog from YAML file

        Args:
            catalog_path: Path to error_messages.yaml (auto-detected if None)

        Returns:
            True only if the deployed YAML catalog is in use. False means the
            built-in fallback is loaded — the platform still answers, but the
            deployed catalog is NOT what it is answering from (#12969).
        """
        if self._initialized and catalog_path is None:
            # Already loaded — report which catalog, not merely that one loaded.
            return self.source == SOURCE_YAML

        # Auto-detect catalog path (Issue #912: try multiple locations)
        if catalog_path is None:
            catalog_path = self._resolve_catalog_path()

        if catalog_path is None or not catalog_path.exists():
            # Issue #912: the built-in fallback still prevents an HTTP 500 when
            # the YAML is missing, and that stays. #12969: it no longer reports
            # success. Returning True made "the deployed catalog is in use" and
            # "the deployed catalog was never found" the same answer — and it
            # was the second one on every host, for as long as the install had
            # existed, while the fallback happened to agree so nothing showed.
            self._load_builtin_fallback()
            return False

        try:
            # Load YAML catalog
            with open(catalog_path, "r", encoding="utf-8") as f:
                self._raw_data = yaml.safe_load(f)

            self._catalog_path = catalog_path
            self._parse_catalog()
            self.source = SOURCE_YAML
            self._initialized = True

            logger.info(
                "Loaded error catalog: %d errors from %s",
                len(self._catalog),
                catalog_path,
            )
            return True

        except Exception as e:
            logger.error("Failed to load error catalog: %s", e, exc_info=True)
            self._load_builtin_fallback()
            return False

    def _parse_catalog(self):
        """Parse raw YAML data into ErrorDefinition objects (Issue #315 - uses helpers)"""
        if not self._raw_data:
            return

        self._catalog.clear()

        # Iterate through component sections (knowledge_base, authentication, etc.)
        for component_name, errors in self._raw_data.items():
            # Skip metadata fields
            if component_name in _METADATA_FIELDS:
                continue
            if not isinstance(errors, dict):
                continue
            # Parse each error code using helper
            for error_code, error_data in errors.items():
                error_def = _parse_single_error(error_code, error_data)
                if error_def:
                    self._catalog[error_code] = error_def

    def get_error(self, error_code: str) -> ErrorDefinition | None:
        """
        Retrieve error definition by code

        Args:
            error_code: Error code (e.g., "KB_0001", "LLM_0002")

        Returns:
            ErrorDefinition if found, None otherwise
        """
        # Lazy load catalog on first access
        self.ensure_loaded()

        return self._catalog.get(error_code)

    def get_error_message(self, error_code: str, default: str = "Unknown error") -> str:
        """
        Get error message by code with fallback

        Args:
            error_code: Error code to lookup
            default: Default message if code not found

        Returns:
            Error message string
        """
        error = self.get_error(error_code)
        return error.message if error else default

    def validate_code(self, error_code: str) -> bool:
        """
        Check if error code exists in catalog

        Args:
            error_code: Error code to validate

        Returns:
            True if code exists, False otherwise
        """
        self.ensure_loaded()

        return error_code in self._catalog

    def list_codes_by_component(self, component_prefix: str) -> list[str]:
        """
        List all error codes for a component

        Args:
            component_prefix: Component prefix (e.g., "KB", "LLM", "AUTH")

        Returns:
            List of error codes matching prefix
        """
        self.ensure_loaded()

        return [code for code in self._catalog if code.startswith(component_prefix + "_")]

    def get_catalog_stats(self) -> dict:
        """
        Get statistics about loaded catalog

        Returns:
            Dictionary with catalog statistics
        """
        self.ensure_loaded()

        # Count errors by category
        category_counts: Dict[str, int] = {}
        for error in self._catalog.values():
            cat_name = error.category.value
            category_counts[cat_name] = category_counts.get(cat_name, 0) + 1

        # Count errors by component
        component_counts: Dict[str, int] = {}
        for code in self._catalog:
            component = code.split("_")[0]
            component_counts[component] = component_counts.get(component, 0) + 1

        return {
            "total_errors": len(self._catalog),
            "catalog_path": str(self._catalog_path) if self._catalog_path else None,
            "source": self.source,
            "version": self._raw_data.get("version") if self._raw_data else None,
            "last_updated": (self._raw_data.get("last_updated") if self._raw_data else None),
            "by_category": category_counts,
            "by_component": component_counts,
        }

    def ensure_loaded(self) -> None:
        """Load the catalog once if nothing has loaded it yet; readers of ``source`` call this first (#20894)."""
        if self._initialized:
            return
        with self._load_lock:
            if not self._initialized:  # re-checked under the lock: the thread ahead of us may have loaded it
                self.load_catalog()

    @property
    def catalog_path(self) -> Path | None:
        """Where the loaded catalog came from, or None when on the built-ins."""
        return self._catalog_path

    def reload_catalog(self) -> bool:
        """
        Force reload catalog from disk

        Returns:
            True only if the deployed YAML catalog is in use after the reload;
            False if it fell back to the built-ins (#12969).
        """
        self._initialized = False
        self.source = SOURCE_UNLOADED
        return self.load_catalog(self._catalog_path)


get_error_catalog_instance = lazy_singleton(ErrorCatalog)
"""Get the singleton ErrorCatalog instance (thread-safe)."""


# Convenience functions for direct access
def get_error(error_code: str) -> ErrorDefinition | None:
    """
    Get error definition by code (convenience function)

    Args:
        error_code: Error code (e.g., "KB_0001")

    Returns:
        ErrorDefinition if found, None otherwise

    Example:
        error = get_error("KB_0001")
        if error:
            logger.info("%s - Status: %s", error.message, error.status_code)
    """
    catalog = get_error_catalog_instance()
    return catalog.get_error(error_code)


def get_error_message(error_code: str, default: str = "Unknown error") -> str:
    """
    Get error message by code with fallback (convenience function)

    Args:
        error_code: Error code to lookup
        default: Default message if not found

    Returns:
        Error message string

    Example:
        message = get_error_message("LLM_0001", "LLM service unavailable")
    """
    catalog = get_error_catalog_instance()
    return catalog.get_error_message(error_code, default)


def validate_error_code(error_code: str) -> bool:
    """
    Validate error code exists in catalog (convenience function)

    Args:
        error_code: Error code to validate

    Returns:
        True if code exists

    Example:
        if validate_error_code("AUTH_0001"):
            logger.info("Valid error code")
    """
    catalog = get_error_catalog_instance()
    return catalog.validate_code(error_code)


# Loaded at first use, never at import (#20894): every accessor calls ensure_loaded().
