# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""What stops media work that has no length limit (#23731), in words a user can be shown.

A small file that unpacks into a huge one (#17778) is stopped by the disk: work stops while a configured reserve
is still free. The one size the WAV format itself cannot hold is named here too.
"""

from __future__ import annotations

import shutil

from autobot_shared.env_registry import env


class MediaLimitError(RuntimeError):
    """Media work that cannot go on: *status_code* and the fixed *user_message* answer a request (#17601)."""

    status_code = 422
    user_message = "This recording cannot be processed."


class DiskReserveError(MediaLimitError):
    """Going on would use up the reserved disk space."""

    status_code = 507
    user_message = "Not enough free disk space for this recording. Free up disk space and try again."


class AudioTooLongError(MediaLimitError):
    """The decoded recording is larger than one WAV file can describe."""

    user_message = (
        "This recording is longer than can be decoded into one file (about 37 hours). "
        "Split it into shorter parts and try again."
    )

    def __init__(self) -> None:
        super().__init__(self.user_message)


class DecodingStalledError(MediaLimitError):
    """Decoding stopped making progress, so the file is not handed to another decoder either."""

    status_code = 504
    user_message = "Decoding this recording stopped making progress. Check the file and try again."

    def __init__(self) -> None:
        super().__init__(self.user_message)


def require_disk_reserve(directory: str, upcoming_bytes: int = 0) -> None:
    """Raise :class:`DiskReserveError` when writing *upcoming_bytes* to *directory* would reach the reserve."""
    reserve = int(env("AUTOBOT_MEDIA_DISK_RESERVE_BYTES"))
    if shutil.disk_usage(directory).free - upcoming_bytes < reserve:
        raise DiskReserveError(
            f"Not enough free disk space for this recording: {reserve // 2**20} MB is kept free. "
            "Free up disk space and try again."
        )
