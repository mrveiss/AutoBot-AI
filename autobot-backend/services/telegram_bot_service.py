# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Telegram Bot Service (MVA-2074, MVA-2075, #9606)

Manages Telegram bot instance, sends messages via Bot API,
handles webhook verification, and supports file/photo uploads.

Security: Bot tokens and webhook secrets are encrypted at rest using
AES-256-GCM field encryption (see autobot_shared.field_encryption).
"""

from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from autobot_shared.field_encryption import is_plaintext, open_tagged, seal_tagged, storage_context
from autobot_shared.http_client import get_http_client
from autobot_shared.http_egress_guard import EGRESS_POLICY
from autobot_shared.logging_manager import get_logger
from autobot_shared.redis_client import get_redis_client
from autobot_shared.redis_utils import decode_redis_value
from autobot_shared.secret_redaction import LOG_MASK
from autobot_shared.security.failure_description import describe_failure
from autobot_shared.security.redaction import safe_log_text
from services.channel_media import read_body
from services.gateway.egress_governor import RecipientKind, egress_governor

logger = get_logger(__name__)

# Redis keys for storing Telegram bot config
TELEGRAM_BOT_TOKEN_KEY = (
    "autobot:settings:telegram_bot_token"  # nosec B105  # Redis key name for storing the token, not the token itself
)
TELEGRAM_WEBHOOK_SECRET_KEY = "autobot:settings:telegram_webhook_secret"  # nosec B105  # Redis key name for storing the
# The bot's own numeric Telegram user id (getMe().id), not a secret — feeds
# the Gateway ingest self-filter (#14028), see api/telegram_bot.py.
TELEGRAM_BOT_ID_KEY = "autobot:settings:telegram_bot_id"
# How updates arrive, "webhook" or "polling" (#19010), see services/telegram_polling.py.
TELEGRAM_INGEST_MODE_KEY = "autobot:settings:telegram_ingest_mode"


#: How Telegram answers a token it doesn't know, and one that isn't shaped like a token.
_TOKEN_REFUSED = (401, 404)


def _context(redis_key: str) -> str:
    """Where a sealed Telegram credential is stored; the seal is bound to it (#17981)."""
    return storage_context("redis", redis_key)


async def _read_sealed(redis: Any, redis_key: str) -> Optional[str]:
    """Return the stored credential, ``None`` only when none is stored.

    A value that cannot be decrypted raises ``FieldDecryptionError``. It never
    reads as "not configured", which would invite a save over the credential (#17981).
    """
    raw = await redis.get(redis_key)
    if not raw:
        return None
    value = decode_redis_value(raw)
    if is_plaintext(value):
        logger.warning("Telegram credential %s is stored in plaintext (not encrypted)", redis_key)
    return open_tagged(value, context=_context(redis_key))


class TelegramRequestFailed(RuntimeError):
    """Telegram refused a request, or gave no answer (no *status*).

    The HTTP client's own error quotes the address, which holds the bot token.
    """

    def __init__(self, status: Optional[int] = None, reason: Optional[str] = None) -> None:
        super().__init__(reason or (f"Telegram answered HTTP {status}" if status else "Telegram gave no answer"))
        self.status = status


class TelegramBotService:
    """Service for managing Telegram bot interactions."""

    def __init__(self, bot_token: Optional[str] = None):
        """
        Initialize Telegram bot service.

        Args:
            bot_token: Telegram Bot API token (optional, will load from Redis if not provided)
        """
        self.bot_token = bot_token
        self.base_url = f"https://api.telegram.org/bot{bot_token}" if bot_token else None

    @classmethod
    async def from_redis(cls) -> "TelegramBotService":
        """
        Load bot token from Redis and create service instance.

        Security: Automatically decrypts encrypted tokens (prefixed with 'enc:').
        """
        redis = await get_redis_client(async_client=True)
        if redis is None:
            logger.error("Redis client not available for Telegram bot service")
            return cls(bot_token=None)

        bot_token = await _read_sealed(redis, TELEGRAM_BOT_TOKEN_KEY)
        if bot_token is None:
            logger.warning("No Telegram bot token found in Redis")

        return cls(bot_token=bot_token)

    async def _refused(
        self, action: str, response: Any, *sent: str, code: Optional[int] = None
    ) -> TelegramRequestFailed:
        """Log why Telegram refused *action*, and return the error to raise.

        *code* is the error code of a refusal that came with HTTP 200.
        The answer may quote the request, so the bot token and the other credentials *sent* are taken out of it.
        """
        answer = await response.text()
        for value in (self.bot_token, *sent):
            answer = answer.replace(value, LOG_MASK) if value else answer
        status = code or response.status
        logger.error("Telegram %s failed: %s - %s", action, status, safe_log_text(answer))
        return TelegramRequestFailed(status)

    async def _egress_denied(
        self,
        chat_id: str,
        reply_to_message_id: Optional[int] = None,
        require_approval: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """The egress gate every live Telegram send passes through (#14270).

        One helper rather than the check inlined per method: this class has three
        senders that each reach the Bot API, and the first version of #14270 gated
        only ``send_message``, not ``send_photo`` and ``send_document``. A copied
        guard is a guard the next sender silently omits.

        Returns the denial response to hand straight back, or ``None`` to proceed.

        ``chat_id`` is recorded and logged unmasked — deliberately. It is an
        opaque identifier scoped to this bot's own token, not directly usable
        outside this system the way a phone number is; masking it would only
        make the record useless for locating which conversation was blocked.
        See the channel-identity rule in ``services.gateway.egress_governor``
        (#14540), pinned by ``TestChannelIdentityRule``.

        The denial response carries ``verdict.safe_reason``, never
        ``verdict.reason`` — the latter is the audit-facing text and, once a
        real approver is registered (#14068), can carry raw exception text
        from whatever the approver touched (#14539).
        """
        verdict = await egress_governor.gate(
            platform="telegram",
            recipient=str(chat_id),
            kind=RecipientKind.OPAQUE,
            what="Telegram send",
            message_id=str(reply_to_message_id or ""),
            require_approval=require_approval,
        )
        if verdict.allowed:
            return None
        return egress_governor.denial_payload(verdict)

    async def send_message(
        self,
        chat_id: str,
        text: str,
        reply_to_message_id: Optional[int] = None,
        parse_mode: str = "Markdown",
        require_approval: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Send a message via Telegram Bot API.

        Args:
            chat_id: Telegram chat ID
            text: Message text
            reply_to_message_id: Optional message ID to reply to
            parse_mode: Message formatting mode (Markdown or HTML)

        Returns:
            API response dict

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": parse_mode,
        }

        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id

        # Egress governance (#14270). This is the live send seam — the Gateway's
        # governed path (#14067) is dormant, so without this the bytes reach a
        # real person with no record and no gate. Audit-only until armed.
        # require_approval=False is the operational-alert exemption: an alert about
        # a failure — APPROVAL_NEEDED above all — must never be gated by the
        # approval system it exists to serve, or arming the policy deadlocks it.
        # Callers opt into that explicitly; the default (None) follows the env flag.
        denied = await self._egress_denied(chat_id, reply_to_message_id, require_approval)
        if denied:
            return denied

        url = f"{self.base_url}/sendMessage"
        async with get_http_client().tracked_request("POST", url, json=payload) as response:
            if response.status != 200:
                raise await self._refused("sendMessage", response)

            result = await response.json()
            logger.info(f"Sent Telegram message to chat {chat_id}")
            return result

    async def set_webhook(self, webhook_url: str, secret_token: str) -> Dict[str, Any]:
        """
        Set the webhook URL for receiving Telegram updates with secret token.

        Args:
            webhook_url: Public HTTPS URL where Telegram will send updates
            secret_token: Secret token for webhook authentication

        Returns:
            API response dict

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        url = f"{self.base_url}/setWebhook"
        payload = {
            "url": webhook_url,
            "secret_token": secret_token,
        }
        async with get_http_client().tracked_request("POST", url, json=payload) as response:
            if response.status != 200:
                raise await self._refused("setWebhook", response, secret_token, webhook_url)

            result = await response.json()
            if result.get("ok") is False:
                code = result.get("error_code")
                raise await self._refused("setWebhook", response, secret_token, webhook_url, code=code)
            if not result.get("ok"):  # neither done nor refused
                raise TelegramRequestFailed()
            # The host only: a path can hold a token
            logger.info("Set the Telegram webhook to host %s", urlsplit(webhook_url).hostname)
            return result

    async def get_webhook_info(self) -> Dict[str, Any]:
        """
        Get current webhook information.

        Returns:
            Webhook info dict

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        url = f"{self.base_url}/getWebhookInfo"
        async with get_http_client().tracked_request("GET", url) as response:
            if response.status != 200:
                raise await self._refused("getWebhookInfo", response)

            result = await response.json()
            return result

    async def get_file(self, file_id: str) -> Dict[str, Any]:
        """
        Get file metadata from Telegram (MVA-2075).

        Args:
            file_id: Telegram file ID

        Returns:
            File metadata including file_path for download

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        url = f"{self.base_url}/getFile"
        payload = {"file_id": file_id}
        async with get_http_client().tracked_request("POST", url, json=payload, guard_egress=EGRESS_POLICY) as response:
            if response.status != 200:
                raise await self._refused("getFile", response)

            result = await response.json()
            if result.get("ok"):
                return result.get("result", {})
            return {}

    async def download_file(self, file_path: str, max_bytes: Optional[int] = None) -> bytes:
        """
        Download file content from Telegram servers (MVA-2075).

        Args:
            file_path: File path from getFile response
            max_bytes: Stop with MediaTooLarge past this size

        Returns:
            File content as bytes

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token:
            raise ValueError("Telegram bot token not configured")

        download_url = f"https://api.telegram.org/file/bot{self.bot_token}/{file_path}"

        async with get_http_client().tracked_request("GET", download_url, guard_egress=EGRESS_POLICY) as response:
            if response.status != 200:
                raise await self._refused("file download", response)

            content = await read_body(response, max_bytes)
            logger.info("Downloaded a file from Telegram (%d bytes)", len(content))
            return content

    async def send_photo(
        self,
        chat_id: str,
        photo: str,
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        message_thread_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Send a photo via Telegram Bot API (MVA-2075).

        Args:
            chat_id: Telegram chat ID
            photo: File ID or URL
            caption: Optional caption text
            reply_to_message_id: Optional message ID to reply to
            message_thread_id: Optional thread ID for group chats

        Returns:
            API response dict

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "photo": photo,
        }

        if caption:
            payload["caption"] = caption
            payload["parse_mode"] = "Markdown"

        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id

        if message_thread_id:
            payload["message_thread_id"] = message_thread_id

        denied = await self._egress_denied(chat_id, reply_to_message_id)
        if denied:
            return denied

        url = f"{self.base_url}/sendPhoto"
        async with get_http_client().tracked_request("POST", url, json=payload) as response:
            if response.status != 200:
                raise await self._refused("sendPhoto", response)

            result = await response.json()
            logger.info(f"Sent photo to Telegram chat {chat_id}")
            return result

    async def send_document(
        self,
        chat_id: str,
        document: str,
        caption: Optional[str] = None,
        reply_to_message_id: Optional[int] = None,
        message_thread_id: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Send a document via Telegram Bot API (MVA-2075).

        Args:
            chat_id: Telegram chat ID
            document: File ID or URL
            caption: Optional caption text
            reply_to_message_id: Optional message ID to reply to
            message_thread_id: Optional thread ID for group chats

        Returns:
            API response dict

        Raises:
            ValueError: If bot token not configured
            TelegramRequestFailed: If Telegram refuses the request
        """
        if not self.bot_token or not self.base_url:
            raise ValueError("Telegram bot token not configured")

        payload: Dict[str, Any] = {
            "chat_id": chat_id,
            "document": document,
        }

        if caption:
            payload["caption"] = caption
            payload["parse_mode"] = "Markdown"

        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id

        if message_thread_id:
            payload["message_thread_id"] = message_thread_id

        denied = await self._egress_denied(chat_id, reply_to_message_id)
        if denied:
            return denied

        url = f"{self.base_url}/sendDocument"
        async with get_http_client().tracked_request("POST", url, json=payload) as response:
            if response.status != 200:
                raise await self._refused("sendDocument", response)

            result = await response.json()
            logger.info(f"Sent document to Telegram chat {chat_id}")
            return result

    async def get_me(self) -> Optional[Dict[str, Any]]:
        """
        Call Telegram's getMe to fetch this bot's own account info.

        Backs both token verification (``verify_token``) and resolving the
        bot's own numeric id for the Gateway ingest self-filter (#14028) —
        Telegram does not normally echo a bot's own outbound message back
        through its own inbound webhook, but deriving and persisting the real
        id (``api/telegram_bot.py::configure_telegram_bot``) is still cheaper
        and more correct than leaving that guard unconfigured by default.

        Returns:
            Telegram's ``result`` object (id, username, …), or None when there is no token or Telegram says it is wrong.

        Raises:
            TelegramRequestFailed: If Telegram said nothing about the token: a limit, an outage, no connection or an
                answer without the bot's data
        """
        if not self.bot_token or not self.base_url:
            return None

        try:
            url = f"{self.base_url}/getMe"
            async with get_http_client().tracked_request("GET", url) as response:
                if response.status in _TOKEN_REFUSED:
                    return None
                if response.status != 200:
                    raise await self._refused("getMe", response)
                answer = await response.json()
                if not answer.get("ok"):
                    code = answer.get("error_code")
                    if code in _TOKEN_REFUSED:
                        return None
                    raise await self._refused("getMe", response, code=code)
                account = answer.get("result") or {}
                if not account.get("id"):
                    logger.error("Telegram getMe answered without the bot's data")
                    raise TelegramRequestFailed()
                return account
        except TelegramRequestFailed:
            raise
        except Exception as exc:
            logger.error(f"Failed to call Telegram getMe: {describe_failure(exc)}")
            raise TelegramRequestFailed() from None  # the cause quotes the address

    async def verify_token(self) -> bool:
        """
        Verify that the bot token is valid by calling getMe.

        Returns:
            True if token is valid, False otherwise

        Raises:
            TelegramRequestFailed: If Telegram said nothing about the token
        """
        bot_info = await self.get_me()
        if bot_info is not None:
            logger.info(f"Telegram bot verified: @{bot_info.get('username')}")
            return True
        return False


def seal_telegram_config(
    bot_token: str, bot_id: str, ingest_mode: str, webhook_secret: Optional[str] = None
) -> Dict[str, str]:
    """
    The bot's settings as they are stored, for ``store_telegram_config``.

    Security: the token and the webhook secret are encrypted (#9606). The bot's
    own numeric id is no secret; the ingest self-filter compares authors with it (#14028).

    Args:
        bot_token: Telegram Bot API token
        bot_id: Numeric Telegram user id from getMe()
        ingest_mode: How updates arrive, "webhook" or "polling"
        webhook_secret: The secret of a new webhook; without one the stored secret stays
    """
    settings = {
        TELEGRAM_BOT_TOKEN_KEY: seal_tagged(bot_token, context=_context(TELEGRAM_BOT_TOKEN_KEY)),
        TELEGRAM_BOT_ID_KEY: bot_id,
        TELEGRAM_INGEST_MODE_KEY: ingest_mode,
    }
    if webhook_secret:
        sealed = seal_tagged(webhook_secret, context=_context(TELEGRAM_WEBHOOK_SECRET_KEY))
        settings[TELEGRAM_WEBHOOK_SECRET_KEY] = sealed
    return settings


async def store_telegram_config(settings: Dict[str, str]) -> None:
    """Store the settings from ``seal_telegram_config`` in one step: all of them, or none (#24100)."""
    redis = await get_redis_client(async_client=True)
    if redis is None:
        raise RuntimeError("Redis client not available")
    await redis.mset(settings)
    logger.info("Saved the Telegram bot settings to Redis")


async def get_telegram_bot_token() -> Optional[str]:
    """
    Get Telegram bot token from Redis (decrypted).

    Returns:
        Decrypted bot token or None if not configured
    """
    redis = await get_redis_client(async_client=True)
    if redis is None:
        logger.error("Redis client not available")
        return None

    return await _read_sealed(redis, TELEGRAM_BOT_TOKEN_KEY)


async def get_telegram_bot_id() -> Optional[str]:
    """
    Get this bot's own Telegram user id, resolved at ``configure_telegram_bot``
    time (#14028).

    Returns:
        The bot's numeric Telegram user id as a string, or None if not yet resolved.
    """
    redis = await get_redis_client(async_client=True)
    if redis is None:
        return None

    bot_id = await redis.get(TELEGRAM_BOT_ID_KEY)
    if bot_id is None:
        return None
    return decode_redis_value(bot_id)


async def get_telegram_webhook_secret() -> Optional[str]:
    """
    Get Telegram webhook secret from Redis with decryption.

    Security: Automatically decrypts encrypted secrets (prefixed with 'enc:').

    Returns:
        Decrypted webhook secret or None if not configured
    """
    redis = await get_redis_client(async_client=True)
    if redis is None:
        logger.error("Redis client not available")
        return None

    return await _read_sealed(redis, TELEGRAM_WEBHOOK_SECRET_KEY)
