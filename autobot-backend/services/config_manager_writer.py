# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Direct ``config_manager`` writes under the one config write lock (#21858).

Each helper holds ``services.config_write_lock.CONFIG_WRITE_LOCK`` for its whole
read, write and save, so it cannot interleave with a ``ConfigService`` write or a
rollback. The agent-config variants that return the prior value live in
``agent_config_writer``. Synchronous: never call these while holding an await point open.
"""

from services.config_write_lock import locked_config_write


@locked_config_write
def set_nested_and_save(config_manager, key: str | tuple[str, ...], value) -> None:
    """Write *value* at *key* and save, as one locked operation; a failed save leaves nothing pending."""
    with config_manager.settings_write():
        config_manager.set_nested(key, value)
        config_manager.save_settings()


@locked_config_write
def merge_nested_and_save(config_manager, key: str, changes: dict) -> dict:
    """Read the dict at *key*, merge *changes* into a copy, save, and return the merged dict."""
    with config_manager.settings_write():
        merged = dict(config_manager.get_nested(key, {}))
        merged.update(changes)
        config_manager.set_nested(key, merged)
        note = getattr(config_manager, "note_submitted", None)  # a store that keeps no change record has none
        if note is not None:
            note(key, changes)
        config_manager.save_settings()
    return merged
