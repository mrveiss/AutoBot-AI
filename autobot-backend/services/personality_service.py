# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Personality Profile Service

Manages AutoBot's personality profiles — named, structured identity documents
that shape tone, character traits, operating style, and hard limits.

Profiles are stored as individual JSON files under resources/personalities/.
index.json tracks which profile is active and whether personality is enabled.

Related Issue: #964 - Multi-profile personality system
"""

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List

from autobot_shared.generated_file_output import write_atomically
from autobot_shared.logging_manager import get_logger
from autobot_shared.ssot_config import config
from autobot_shared.supported_languages import SUPPORTED_LANGUAGES
from autobot_shared.time_utils import utc_timestamp

logger = get_logger(__name__)

_PERSONALITIES_DIR = Path(config.base_dir) / "autobot-backend" / "resources" / "personalities"

# Fallback for local dev (relative to this file)
_DEV_PERSONALITIES_DIR = Path(__file__).parent.parent / "resources" / "personalities"

_SYSTEM_PROFILES = {"default", "professional", "rude"}

_TONE_VALUES = ("direct", "professional", "casual", "technical")


def _personalities_dir() -> Path:
    """Return the personalities directory, preferring the installed path."""
    if _PERSONALITIES_DIR.exists():
        return _PERSONALITIES_DIR
    return _DEV_PERSONALITIES_DIR


@dataclass
class PersonalityProfile:
    """A named personality profile for AutoBot."""

    id: str
    name: str
    tagline: str = ""
    tone: str = "direct"
    character_traits: List[str] = field(default_factory=list)
    operating_style: List[str] = field(default_factory=list)
    off_limits: List[str] = field(default_factory=list)
    custom_notes: str = ""
    voice_id: str = ""  # Pocket TTS voice override (#1135)
    voice_ids: Dict[str, str] = field(default_factory=dict)  # Per-language voices (#1333)
    language_code: str = "en"  # Response language (#1324)
    is_system: bool = False
    created_by: str = "system"
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        if not self.created_at:
            self.created_at = utc_timestamp()
        if not self.updated_at:
            self.updated_at = self.created_at

    def to_prompt_block(self) -> str:
        """Render the profile as a system-prompt preamble block."""
        lines = [
            f"## Personality: {self.name}",
            f"*{self.tagline}*" if self.tagline else "",
            f"\n**Tone:** {self.tone.capitalize()}",
        ]
        if self.character_traits:
            lines.append("\n**Character Traits:**")
            lines.extend(f"- {t}" for t in self.character_traits)
        if self.operating_style:
            lines.append("\n**Operating Style:**")
            lines.extend(f"- {s}" for s in self.operating_style)
        if self.off_limits:
            lines.append("\n**Off Limits:**")
            lines.extend(f"- {o}" for o in self.off_limits)
        if self.custom_notes:
            lines.append(f"\n**Additional Notes:**\n{self.custom_notes}")
        if self.language_code and self.language_code != "en":
            lang_name = SUPPORTED_LANGUAGES.get(self.language_code, self.language_code)
            lines.append(f"\n**Response Language:** Always respond in" f" {lang_name} ({self.language_code}).")
        return "\n".join(line for line in lines if line is not None)


def _load_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _save_json(path: Path, data: dict) -> None:
    """Replace the file whole: a reader in another thread never sees it half written (#24543)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomically(path, json.dumps(data, indent=2, ensure_ascii=False))


class PersonalityManager:
    """
    Manages personality profiles stored in resources/personalities/.

    Issue #964: Supports multiple profiles, activation, reset-to-default,
    and user-created custom profiles.
    """

    def __init__(self) -> None:
        self._dir = _personalities_dir()
        self._index_path = self._dir / "index.json"
        self._default_path = self._dir / "default.json"

    # ------------------------------------------------------------------
    # Index helpers
    # ------------------------------------------------------------------

    def _readable_index(self) -> dict | None:
        """index.json as read once; None for one that is there and cannot be read. A missing one is seeded."""
        if not self._index_path.exists():
            return self._seed_index()
        try:
            index = _load_json(self._index_path)
        except Exception as exc:
            logger.error("Failed to read personality index: %s", exc)
            return None
        if isinstance(index, dict):
            return index
        logger.error("Failed to read personality index: it is not an object")
        return None

    def _read_index(self) -> dict:
        """Read index.json; return seeded defaults if missing, and the built-in ones if it cannot be read."""
        index = self._readable_index()
        return {"active_id": "default", "enabled": True, "profiles": []} if index is None else index

    def _write_index(self, index: dict) -> None:
        _save_json(self._index_path, index)

    def _seed_index(self) -> dict:
        """Write initial index.json from whatever profile files exist."""
        profiles = []
        for pid in _SYSTEM_PROFILES:
            p = self._dir / f"{pid}.json"
            if p.exists():
                try:
                    data = _load_json(p)
                    profiles.append({"id": pid, "name": data.get("name", pid), "is_system": True})
                except Exception:
                    logger.debug("Suppressed exception in try block", exc_info=True)
        index: Dict = {"active_id": "default", "enabled": True, "profiles": profiles}
        self._write_index(index)
        return index

    def _update_index_entry(self, index: dict, pid: str, name: str, is_system: bool) -> None:
        entries = [e for e in index["profiles"] if e["id"] != pid]
        entries.append({"id": pid, "name": name, "is_system": is_system})
        index["profiles"] = entries

    def _remove_index_entry(self, index: dict, pid: str) -> None:
        index["profiles"] = [e for e in index["profiles"] if e["id"] != pid]

    # ------------------------------------------------------------------
    # Profile file helpers
    # ------------------------------------------------------------------

    def _profile_path(self, pid: str) -> Path:
        return self._dir / f"{pid}.json"

    def _load_profile(self, pid: str) -> PersonalityProfile | None:
        path = self._profile_path(pid)
        if not path.exists():
            return None
        try:
            data = _load_json(path)
            return PersonalityProfile(**{k: v for k, v in data.items()})
        except Exception as exc:
            logger.error("Failed to load personality %s: %s", pid, exc)
            return None

    def _save_profile(self, profile: PersonalityProfile) -> None:
        _save_json(self._profile_path(profile.id), asdict(profile))

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def list_profiles(self) -> List[dict]:
        """Return index profile list (id, name, is_system, active)."""
        index = self._read_index()
        active = index.get("active_id")
        result = []
        for entry in index.get("profiles", []):
            result.append({**entry, "active": entry["id"] == active})
        return result

    def get_profile(self, pid: str) -> PersonalityProfile | None:
        """Return a specific profile by id, or None if not found."""
        return self._load_profile(pid)

    def create_profile(self, name: str, created_by: str = "user", **kwargs) -> PersonalityProfile:
        """
        Create a new user profile, optionally copying fields from kwargs.

        Generates a UUID-based id so it never collides with system profiles.
        """
        pid = str(uuid.uuid4())[:8]
        profile = PersonalityProfile(
            id=pid,
            name=name,
            tagline=kwargs.get("tagline", ""),
            tone=kwargs.get("tone", "direct"),
            character_traits=list(kwargs.get("character_traits", [])),
            operating_style=list(kwargs.get("operating_style", [])),
            off_limits=list(kwargs.get("off_limits", [])),
            custom_notes=kwargs.get("custom_notes", ""),
            voice_id=kwargs.get("voice_id", ""),
            voice_ids=dict(kwargs.get("voice_ids", {})),
            language_code=kwargs.get("language_code", "en"),
            is_system=False,
            created_by=created_by,
        )
        self._save_profile(profile)
        index = self._read_index()
        self._update_index_entry(index, pid, name, False)
        self._write_index(index)
        logger.info("Personality profile created: %s (%s)", name, pid)
        return profile

    def update_profile(self, pid: str, updates: dict) -> PersonalityProfile:
        """
        Update an existing profile's fields.

        Raises ValueError if profile not found.
        System profiles can be updated (to allow minor edits) but not deleted.
        """
        profile = self._load_profile(pid)
        if profile is None:
            raise ValueError(f"Personality profile not found: {pid}")
        allowed = {
            "name",
            "tagline",
            "tone",
            "character_traits",
            "operating_style",
            "off_limits",
            "custom_notes",
            "voice_id",
            "voice_ids",
            "language_code",
        }
        for key, val in updates.items():
            if key in allowed:
                setattr(profile, key, val)
        profile.updated_at = utc_timestamp()
        self._save_profile(profile)
        index = self._read_index()
        self._update_index_entry(index, pid, profile.name, profile.is_system)
        self._write_index(index)
        logger.info("Personality profile updated: %s", pid)
        return profile

    def delete_profile(self, pid: str) -> None:
        """
        Delete a user-created profile.

        Raises ValueError if profile is a system profile or not found.
        If the deleted profile was active, falls back to 'default'.
        """
        if pid in _SYSTEM_PROFILES:
            raise ValueError(f"Cannot delete system profile: {pid}")
        path = self._profile_path(pid)
        if not path.exists():
            raise ValueError(f"Personality profile not found: {pid}")
        path.unlink()
        index = self._read_index()
        self._remove_index_entry(index, pid)
        if index.get("active_id") == pid:
            index["active_id"] = "default"
        self._write_index(index)
        logger.info("Personality profile deleted: %s", pid)

    def activate_profile(self, pid: str) -> None:
        """Set the active profile. Raises ValueError if not found."""
        if not self._profile_path(pid).exists():
            raise ValueError(f"Personality profile not found: {pid}")
        index = self._read_index()
        index["active_id"] = pid
        self._write_index(index)
        logger.info("Personality profile activated: %s", pid)

    def reset_profile(self, pid: str) -> PersonalityProfile:
        """
        Reset a profile's content to match the default profile.

        For system profiles: restores the profile file from default.json
        content, preserving id/name/is_system. For user profiles: overwrites
        all trait fields with default values, giving a clean starting point.
        Raises ValueError if default.json or the target profile is missing.
        """
        default = self._load_profile("default")
        if default is None:
            raise ValueError("default.json missing — cannot reset")
        profile = self._load_profile(pid)
        if profile is None:
            raise ValueError(f"Personality profile not found: {pid}")
        profile.tagline = default.tagline
        profile.tone = default.tone
        profile.character_traits = list(default.character_traits)
        profile.operating_style = list(default.operating_style)
        profile.off_limits = list(default.off_limits)
        profile.custom_notes = ""
        profile.language_code = default.language_code
        profile.updated_at = utc_timestamp()
        self._save_profile(profile)
        logger.info("Personality profile reset to default: %s", pid)
        return profile

    def get_active_profile(self, *, require_index: bool = False) -> PersonalityProfile | None:
        """Return the active profile if personality is enabled, else None.

        With *require_index*, an index that cannot be read or names no active profile gives None instead of
        the default profile: for a caller that grants something by what the profile names (#24385).
        """
        index = self._readable_index() if require_index else self._read_index()
        if index is None or not index.get("enabled", True):
            return None
        active_id = index.get("active_id") if require_index else index.get("active_id", "default")
        return self._load_profile(active_id) if active_id else None

    def set_enabled(self, enabled: bool) -> None:
        """Toggle personality on or off globally."""
        index = self._read_index()
        index["enabled"] = enabled
        self._write_index(index)
        logger.info("Personality %s", "enabled" if enabled else "disabled")

    def is_enabled(self) -> bool:
        return self._read_index().get("enabled", True)


# Module-level singleton
_manager: PersonalityManager | None = None


def get_personality_manager() -> PersonalityManager:
    """Return the module-level PersonalityManager singleton."""
    global _manager
    if _manager is None:
        _manager = PersonalityManager()
    return _manager


def resolve_voice_id(request_voice_id: str = "", language: str = "") -> str:
    """Resolve the TTS voice id from request, active personality, or default.

    Priority: explicit request voice_id > active profile per-language
    voice_ids[language] > active profile voice_id > "" (worker DEFAULT_VOICE).
    The voice id is a library/builtin name or an uploaded ``.safetensors``
    profile id; never the user's STT input audio (#10561, #1135, #1333).
    A voice the request does not name is taken from a readable index only, so it
    is one that a request naming it would be offered (#24385).
    """
    if request_voice_id:
        return request_voice_id
    try:
        profile = get_personality_manager().get_active_profile(require_index=True)
        if profile:
            per_lang = profile.voice_ids.get(language) if language else None
            return per_lang or profile.voice_id or ""
    except Exception:
        pass
    return ""
