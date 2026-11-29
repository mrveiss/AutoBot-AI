# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""sync-env.sh writes each VITE_ key only to an app that reads it (#18566).

The script wrote all 22 mapped keys to ``autobot-slm-frontend/.env`` although
eleven of them (timeouts, retries, debug, several ports) are read only by the
main app, ``autobot-frontend``. It now routes keys: ``MAIN_ONLY_KEYS`` land in
``autobot-frontend/.env`` alone, every other mapped key lands in both.

"Reads" is derived by grepping each app's ``src/`` and ``vite.config.*`` for the
key as a whole word. The test fails when the script's routing sends a key to an
app that never reads it, or to no app at all.
"""

from __future__ import annotations

import re
from pathlib import Path

from repo_tests._paths import repo_root

_ROOT = repo_root()
_SCRIPT = _ROOT / "autobot-infrastructure" / "shared" / "scripts" / "sync-env.sh"
_APPS = {"main": "autobot-frontend", "slm": "autobot-slm-frontend"}
_MIN_MAPPED_KEYS = 20
_MAPPED = re.compile(r'^\s*echo "(VITE_[A-Z0-9_]+)=\$value"', re.MULTILINE)
_MAIN_ONLY = re.compile(r"MAIN_ONLY_KEYS=\((.*?)\)", re.DOTALL)
_SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".vue", ".mjs", ".cjs", ".mts"}


def written_targets(script_text: str) -> dict[str, set[str]]:
    """Map each statically mapped VITE_ key to the apps the script writes it to."""
    main_only = set(_MAIN_ONLY.search(script_text).group(1).split()) if _MAIN_ONLY.search(script_text) else set()
    return {key: ({"main"} if key in main_only else {"main", "slm"}) for key in _MAPPED.findall(script_text)}


def _app_sources(app_dir: Path) -> list[Path]:
    files = [p for p in (app_dir / "src").rglob("*") if p.suffix in _SOURCE_SUFFIXES and p.is_file()]
    return files + sorted(app_dir.glob("vite.config.*"))


def app_read_keys(app_dir: Path) -> str:
    """One text blob of everything the app's src/ and vite.config.* contain."""
    return "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in _app_sources(app_dir))


def unread_writes(targets: dict[str, set[str]], blobs: dict[str, str]) -> list[str]:
    """``app:KEY`` for every key written to an app whose sources never mention it."""
    return sorted(
        f"{app}:{key}"
        for key, apps in targets.items()
        for app in sorted(apps)
        if not re.search(rf"\b{re.escape(key)}\b", blobs[app])
    )


def _blobs() -> dict[str, str]:
    return {app: app_read_keys(_ROOT / d) for app, d in _APPS.items()}


def test_every_written_key_is_read_by_the_app_it_lands_in():
    targets = written_targets(_SCRIPT.read_text(encoding="utf-8"))
    assert len(targets) >= _MIN_MAPPED_KEYS, f"parsed only {len(targets)} mapped keys; the parser lost the script"
    bad = unread_writes(targets, _blobs())
    assert not bad, f"sync-env.sh writes keys the target app never reads: {bad}"


def test_every_mapped_key_is_read_by_the_main_app():
    """Main-only routing is only valid if the main app reads the key (it is the superset)."""
    targets = written_targets(_SCRIPT.read_text(encoding="utf-8"))
    assert all("main" in apps for apps in targets.values())


def test_known_bad_routing_is_caught():
    """Control: the pre-fix behaviour (a main-only key written to the SLM) must be flagged."""
    blobs = _blobs()
    assert "VITE_API_TIMEOUT" in blobs["main"] and "VITE_API_TIMEOUT" not in blobs["slm"]
    assert unread_writes({"VITE_API_TIMEOUT": {"main", "slm"}}, blobs) == ["slm:VITE_API_TIMEOUT"]
    legacy = _SCRIPT.read_text(encoding="utf-8").replace("MAIN_ONLY_KEYS=(", "MAIN_ONLY_KEYS=(\n)\nUNUSED=(")
    assert unread_writes(
        written_targets(legacy), blobs
    ), "the guard passed a script that writes main-only keys to the SLM"


def test_main_only_keys_are_declared():
    """The eleven main-only keys the issue measured are the ones routed to the main app alone."""
    text = _SCRIPT.read_text(encoding="utf-8")
    only = {k for k, apps in written_targets(text).items() if apps == {"main"}}
    assert len(only) == 11, sorted(only)
