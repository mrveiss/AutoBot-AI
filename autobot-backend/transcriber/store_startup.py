# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Open the transcriber store at backend startup, then propose relocating an old one (#9044, #23454, #23526).

Called by ``initialization/lifespan._init_transcriber_db``. Both steps are non-critical: a failure logs a
warning and startup goes on. An old store is only ever PROPOSED for relocation; nothing moves without a
human approval (#17038).
"""

from autobot_shared.logging_manager import get_logger

logger = get_logger(__name__)


async def _open_store(app) -> None:
    """Open the one transcriber DB and publish its paths on ``app.state`` for the dependency layer."""
    from transcriber.database import Database
    from transcriber.upload_security import get_upload_base_dir, transcriber_data_dir, transcriber_db_path

    data_dir = transcriber_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    upload_dir = get_upload_base_dir()  # the one the path guard allows (#19823)
    (data_dir / "processed").mkdir(exist_ok=True)
    (data_dir / "exports").mkdir(exist_ok=True)
    db = Database(str(transcriber_db_path()))  # the one file Celery opens too (#23454)
    await db.connect()
    app.state.transcriber_db = db
    app.state.transcriber_upload_dir = str(upload_dir)
    app.state.transcriber_export_dir = str(data_dir / "exports")
    logger.info("Transcriber DB initialized")


async def init_transcriber_store(app) -> None:
    """Open the store, then raise the relocation proposal if an old store is left behind (#23526)."""
    try:
        await _open_store(app)
    except Exception as _tc_err:
        logger.warning("Transcriber DB init failed (non-critical): %s", _tc_err)
    try:
        from transcriber.store_relocation_proposal import propose_store_relocation

        await propose_store_relocation()
    except Exception as _reloc_err:
        logger.warning("Transcriber store relocation proposal failed (non-critical): %s", _reloc_err)
