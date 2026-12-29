# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What the chat-history mixins use from one another, declared once (#20981).

``ChatHistoryManager`` is put together from mixins, and each one calls methods and reads settings that another part
provides. They are declared here for the type checker and nowhere else. At run time this class is empty: a declaration
in it can neither hide the real method nor stand in for a missing one.

Add a line here when a mixin starts to use something of another part; the part that provides it keeps the definition.
"""

from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional

if TYPE_CHECKING:
    import threading


class ChatManagerInterface:
    """The composed manager as its mixins see it. Holds declarations only."""

    if TYPE_CHECKING:
        # State, set by ChatHistoryBase
        history: List[Dict[str, Any]]
        history_file: str
        use_redis: bool
        redis_client: Any
        encryption_enabled: bool
        max_messages: int
        cleanup_threshold: int
        max_session_files: int
        memory_check_counter: int
        memory_check_interval: int
        _counter_lock: threading.Lock
        _session_save_counter: int
        memory_graph: Any
        memory_graph_enabled: bool
        context_manager: Any

        # ChatHistoryBase
        def _get_chats_directory(self) -> str: ...

        async def _init_memory_graph(self) -> None: ...

        # SecurityMixin
        def _encrypt_data(self, data: Dict[str, Any]) -> str: ...

        def _decrypt_data(self, data_str: str) -> Dict[str, Any]: ...

        # FileIOMixin
        async def _atomic_write(
            self, file_path: str, content: str, before_replace: Callable[[], Awaitable[None]] | None = None
        ) -> None: ...

        async def _save_history(self) -> None: ...

        # AnalysisMixin
        def _extract_conversation_metadata(self, messages: List[Dict[str, Any]]) -> Dict[str, Any]: ...

        # MemoryMixin
        def _periodic_memory_check(self) -> None: ...

        async def _cleanup_old_session_files(self) -> None: ...

        # CacheMixin
        async def _async_cache_session(self, cache_key: str, chat_data: Dict[str, Any]) -> Any: ...

        # DeduplicationMixin
        def _dedupe_streaming_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]: ...

        # SessionLockMixin
        async def _locked_update(
            self,
            session_id: str,
            operation: str,
            mutate: Callable[[Dict[str, Any]], Optional[bool]],
            *,
            must_exist: bool = False,
            after: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
            wait_s: Optional[float] = None,
        ) -> Optional[Dict[str, Any]]: ...

        # SessionMixin
        @staticmethod
        def _sanitize_session_id(session_id: str) -> None: ...

        async def _ensure_chats_directory_exists(self, chats_directory: str) -> None: ...

        async def _resolve_session_file_path(self, session_id: str, chats_directory: str) -> str | None: ...

        async def _load_existing_chat_data(
            self, session_id: str, chat_file: str, chats_directory: str
        ) -> Dict[str, Any]: ...

        async def _write_session_to_storage(
            self, chat_file: str, chat_data: Dict[str, Any], before_replace: Callable[[], Awaitable[None]] | None = None
        ) -> None: ...

        async def _update_redis_session_cache(self, session_id: str, chat_data: Dict[str, Any]) -> None: ...

        async def _update_redis_cache_on_save(self, session_id: str, chat_data: Dict[str, Any]) -> None: ...

        async def _delete_session_files(self, session_id: str, chats_directory: str) -> bool: ...

        async def _delete_companion_files(self, session_id: str, chats_directory: str) -> None: ...

        async def _clear_session_redis_cache(self, session_id: str) -> bool: ...

        async def _load_session_from_file(self, session_id: str) -> Dict[str, Any] | None: ...

        async def _existing_chat_file(self, session_id: str) -> str | None: ...

        async def load_session(self, session_id: str) -> List[Dict[str, Any]]: ...

        async def save_session(
            self,
            session_id: str,
            messages: List[Dict[str, Any]] | None = None,
            name: str = "",
            metadata: Dict[str, Any] | None = None,
            append: bool = False,
            replace: bool = False,
            discard: frozenset | None = None,
        ) -> Any: ...
