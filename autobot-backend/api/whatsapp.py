# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
WhatsApp Business API Endpoints (Issue #9007)

Provides the inbound webhook (Meta verification challenge + message delivery)
and admin configuration endpoints for the WhatsApp channel, mirroring the
Telegram bot adapter (``api/telegram_bot.py``):

    Meta servers ──▶ POST /whatsapp/webhook
                       ├─ verify X-Hub-Signature-256 (app secret)
                       ├─ flatten Meta envelope ──▶ GatewayManager.normalize_message
                       │    └─ ingest governance (#14028): bot-self filter / dedup /
                       │       recursion guard — None means dropped, already logged
                       ├─ process_chat_message (AutoBot chat pipeline)
                       └─ WhatsAppIntegration.send_text_message (reply)

Outbound replies reuse ``WhatsAppIntegration`` so opt-in enforcement, error
handling, and PII masking are applied on the send path.

Issue #10267 - Route inbound WhatsApp media/voice into chat pipeline.
"""

from functools import partial
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse

from api.channel_recognition import recognise_here
from api.schemas_chat import ChatMessage
from api.schemas_system import WhatsAppConfigRequest, WhatsAppConfigResponse
from auth_middleware import check_admin_permission
from autobot_shared.env_registry import env
from autobot_shared.error_boundaries import ErrorCategory, with_error_handling
from autobot_shared.logging_manager import get_logger
from autobot_shared.security.constant_time import secure_compare
from autobot_shared.webhook_signature import verify_webhook_signature
from services.channel_media import MediaTooLarge
from services.channel_voice_note import is_whatsapp_voice, reply_text, whatsapp_voice_note, whatsapp_webhook_turn
from services.gateway.gateway_manager import GatewayManager
from services.gateway.ingest_governor import ingest_governor
from services.whatsapp_service import (
    build_integration,
    download_whatsapp_media,
    flatten_messages,
    get_whatsapp_app_secret,
    get_whatsapp_verify_token,
    save_whatsapp_config,
)
from utils.chat_utils import generate_request_id

logger = get_logger(__name__)

router = APIRouter(tags=["whatsapp"])

# Module-level gateway manager — shared, stateless (matches telegram_bot.py)
gateway_manager = GatewayManager()


def _get_chat_session_id(chat_id: str) -> str:
    """Return a stable session ID for a WhatsApp conversation."""
    return f"whatsapp_{chat_id}"


async def send_whatsapp_response(to: str, response_text: str) -> None:
    """Send a text reply back to a WhatsApp user via ``WhatsAppIntegration``."""
    integration = await build_integration()
    if integration is None:
        logger.error("Cannot send WhatsApp reply — channel not configured")
        return
    await integration.send_text_message({"to": to, "body": response_text})

    # Record this agent-authored send for the recursion guard (#14028) — the
    # actual live send seam (GatewayManager.route_message is not reached from
    # this webhook path).
    #
    # No bot-id resolver is registered for "whatsapp" (unlike Telegram):
    # WhatsApp Cloud API's identity spaces differ structurally — an inbound
    # message's "from" is always the user's phone number, never our
    # phone_number_id, so a bot-self comparison could never fire regardless
    # of what it's set to. The recursion guard (this call) and dedup remain
    # the real defenses on this platform; the ingest_governor warn-once log
    # documents the bot-self filter being a no-op here rather than hiding it.
    await ingest_governor.record_agent_send(platform="whatsapp", channel_id=to)


async def _route_to_chat_and_reply(
    request: Request,
    unified_message: Any,
    media_bytes: Optional[bytes] = None,
    media_mime_type: Optional[str] = None,
    media_id: Optional[str] = None,
) -> None:
    """Route a normalized WhatsApp message to chat and send the AI reply.

    Args:
        request:         FastAPI request (used to reach app.state services).
        unified_message: Gateway-normalized message.
        media_bytes:     Raw media bytes downloaded from the Graph API, if the
                         inbound message carried a media attachment (GH#10267).
                         Used only to derive ``file_size``/``mime_type``; the
                         bytes themselves are never persisted (GH#10481).
        media_mime_type: MIME type of the downloaded media, or None.
        media_id:        Graph API media id for lazy re-fetch, or None.
    """
    from api.chat import process_chat_message
    from services.llm_service import get_llm_service
    from utils.chat_utils import get_chat_history_manager
    from utils.lazy_singleton import lazy_init_singleton

    session_id = _get_chat_session_id(unified_message.channel_id)
    request_id = generate_request_id()

    extra_metadata: Dict[str, Any] = {}
    if media_bytes is not None:
        # Attach lightweight media *references* (not raw bytes) so the chat
        # message serializes/persists cleanly. A multimodal consumer re-fetches
        # via media_id with download_whatsapp_media. Mirrors telegram_adapter's
        # has_file reference pattern — file_id/file_type/file_size/mime_type,
        # never raw bytes (GH#10267, GH#10481).
        extra_metadata["has_file"] = True
        extra_metadata["file_type"] = unified_message.metadata.get("message_type", "media")
        if media_bytes:  # empty for a file over the size limit, which was not read
            extra_metadata["file_size"] = len(media_bytes)
        if media_id:
            extra_metadata["media_id"] = media_id
        if media_mime_type:
            extra_metadata["mime_type"] = media_mime_type

    # ChatMessage.content requires >=1 char and an empty turn is meaningless to the
    # model. Media messages often have no caption, so synthesize a placeholder naming
    # the attachment — otherwise caption-less media raises ValidationError and the
    # whole inbound batch is dropped (GH#10481).
    note = await whatsapp_voice_note(unified_message, recognise_here)  # #23107: transcribed, not named
    content = note.content if note else unified_message.message
    if not content and media_bytes is not None:
        content = f"[{extra_metadata.get('file_type', 'media')} attachment]"

    chat_message = ChatMessage(
        content=content,
        role="user",
        session_id=session_id,
        metadata={
            "platform": "whatsapp",
            "whatsapp_user_id": unified_message.user_id,
            "whatsapp_chat_id": unified_message.channel_id,
            **unified_message.metadata,
            **extra_metadata,
        },
    )

    chat_history_manager = get_chat_history_manager(request)
    llm_service = lazy_init_singleton(request.app.state, "llm_service", get_llm_service)
    memory_interface = getattr(request.app.state, "memory_interface", None)

    answering = process_chat_message(
        message=chat_message,
        chat_history_manager=chat_history_manager,
        llm_service=llm_service,
        memory_interface=memory_interface,
        knowledge_base=None,
        config={},
        request_id=request_id,
        author_id=unified_message.user_id,
    )

    await send_whatsapp_response(unified_message.channel_id, await reply_text(note, answering))
    logger.info("Sent WhatsApp reply (session %s)", session_id)


@router.get("/whatsapp/webhook")
async def whatsapp_webhook_verify(request: Request) -> PlainTextResponse:
    """Answer Meta's webhook subscription challenge.

    Meta sends ``hub.mode=subscribe`` with ``hub.verify_token`` and
    ``hub.challenge``; echo the challenge only when the token matches.
    """
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge", "")

    stored_token = await get_whatsapp_verify_token()  # unreadable: one 503 from credential_handlers (#17981)
    if not stored_token:
        logger.error("WhatsApp verify token not configured — failing closed")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Webhook not configured")

    if mode == "subscribe" and secure_compare(token, stored_token):
        return PlainTextResponse(content=challenge)

    logger.warning("WhatsApp webhook verification failed — token mismatch")
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")


async def _fetch_media(raw_message: Dict[str, Any]) -> Optional[Tuple[bytes, Optional[str], str]]:
    """``(bytes, mime type, media id)`` of a non-text message; None, said in the log, when there is none (GH#10267)."""
    media_id = raw_message.get("media_id")
    message_type = raw_message.get("message_type")
    if not media_id:
        logger.info("Received non-text WhatsApp message type=%s (no downloadable media_id)", message_type)
        return None
    try:
        cap = int(env("AUTOBOT_CHANNEL_MEDIA_MAX_BYTES"))
        media_bytes, media_mime_type = await download_whatsapp_media(media_id, max_bytes=cap)
    except MediaTooLarge:
        logger.warning("WhatsApp media is over the size limit (media_id=%s, type=%s)", media_id, message_type)
        return b"", None, media_id  # still a turn: the agent is told a file came
    if media_bytes is None:
        logger.warning("Could not download WhatsApp media (media_id=%s, type=%s) — skipping", media_id, message_type)
        return None
    logger.info(
        "Downloaded WhatsApp media (media_id=%s, type=%s, size=%d bytes)", media_id, message_type, len(media_bytes)
    )
    return media_bytes, media_mime_type, media_id


async def _handle_message(request: Request, raw_message: Dict[str, Any]) -> None:
    """Fetch a message's media where it has any, normalize it and answer it."""
    media: Tuple[Optional[bytes], Optional[str], Optional[str]] = (None, None, None)
    # A voice note is fetched after governance, where it is transcribed (#23107).
    if not raw_message.get("body") and not is_whatsapp_voice(raw_message):
        fetched = await _fetch_media(raw_message)
        if fetched is None:
            return
        media = fetched

    # Normalize, then through ingest governance (bot-self filter / dedup /
    # recursion guard, #14028). None means the message was dropped; already
    # logged why — skip routing without erroring the whole webhook delivery.
    unified_message = await gateway_manager.normalize_message(raw_message)
    if unified_message is None:
        return
    await _route_to_chat_and_reply(request, unified_message, *media)


@router.post("/whatsapp/webhook")
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="whatsapp_webhook",
    error_code_prefix="WHATSAPP",
)
async def whatsapp_webhook(request: Request) -> JSONResponse:
    """Receive WhatsApp webhook deliveries and route messages to chat.

    Security: verifies the ``X-Hub-Signature-256`` HMAC over the raw body using
    the stored app secret (Meta security requirement). Fails closed.

    Text messages are routed immediately.  Media messages (image/video/document)
    are downloaded from the Graph API and attached to the chat message as
    ``has_file`` metadata before dispatch, mirroring the Telegram adapter's
    has_file flow (GH#10267). A voice note is transcribed behind the request,
    in its chat's order (#23107).
    """
    raw_body = await request.body()

    app_secret = await get_whatsapp_app_secret()  # unreadable: one 503 from credential_handlers (#17981)
    if not app_secret:
        logger.error("WhatsApp app secret not configured — failing closed")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Webhook not configured")

    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_webhook_signature(raw_body, signature, app_secret):
        logger.warning("WhatsApp webhook signature verification failed")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    import json

    try:
        webhook_body: Dict[str, Any] = json.loads(raw_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        logger.warning("WhatsApp webhook body is not valid JSON")
        return JSONResponse({"status": "ok"})

    for raw_message in flatten_messages(webhook_body):
        await whatsapp_webhook_turn(raw_message, partial(_handle_message, request, raw_message))

    return JSONResponse({"status": "ok"})


@router.post(
    "/whatsapp/config",
    response_model=WhatsAppConfigResponse,
    dependencies=[Depends(check_admin_permission)],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="configure_whatsapp",
    error_code_prefix="WHATSAPP",
)
async def configure_whatsapp(config: WhatsAppConfigRequest) -> WhatsAppConfigResponse:
    """Configure WhatsApp Business API credentials. Requires admin permission.

    Verifies the access token against the Meta API before persisting.
    """
    await save_whatsapp_config(
        access_token=config.access_token,
        phone_number_id=config.phone_number_id,
        app_secret=config.app_secret,
        verify_token=config.verify_token,
        business_account_id=config.business_account_id,
        base_url=config.base_url,
    )

    integration = await build_integration()
    if integration is None:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Failed to build integration")

    health = await integration.test_connection()
    phone_number = health.details.get("phone_number") if health.details else None
    return WhatsAppConfigResponse(
        status="success",
        message=health.message,
        phone_number=phone_number,
    )


@router.get(
    "/whatsapp/config",
    response_model=WhatsAppConfigResponse,
    dependencies=[Depends(check_admin_permission)],
)
@with_error_handling(
    category=ErrorCategory.SERVER_ERROR,
    operation="get_whatsapp_config",
    error_code_prefix="WHATSAPP",
)
async def get_whatsapp_config() -> WhatsAppConfigResponse:
    """Return current WhatsApp channel status. Requires admin permission."""
    integration = await build_integration()
    if integration is None:
        return WhatsAppConfigResponse(status="not_configured", message="WhatsApp channel not configured")

    health = await integration.test_connection()
    phone_number = health.details.get("phone_number") if health.details else None
    return WhatsAppConfigResponse(
        status="configured",
        message=health.message,
        phone_number=phone_number,
    )
