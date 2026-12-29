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
_SLM_ONLY = re.compile(r"SLM_ONLY_KEYS=\((.*?)\)", re.DOTALL)
_KIT_SRC = "libs/autobot-ui/src"
_SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx", ".vue", ".mjs", ".cjs", ".mts"}


def written_targets(script_text: str) -> dict[str, set[str]]:
    """Map each statically mapped VITE_ key to the apps the script writes it to."""
    main_only = set(_MAIN_ONLY.search(script_text).group(1).split()) if _MAIN_ONLY.search(script_text) else set()
    slm_only = set(_SLM_ONLY.search(script_text).group(1).split()) if _SLM_ONLY.search(script_text) else set()
    both = {"main", "slm"}
    return {
        k: both - ({"slm"} if k in main_only else set()) - ({"main"} if k in slm_only else set())
        for k in _MAPPED.findall(script_text)
    }


def _app_sources(app_dir: Path) -> list[Path]:
    """The app's src/ and vite.config.* plus the shared kit both apps import."""
    files = []
    for src in (app_dir / "src", _ROOT / _KIT_SRC):
        files += [p for p in src.rglob("*") if p.suffix in _SOURCE_SUFFIXES and p.is_file()]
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


def test_known_bad_routing_is_caught():
    """Control: the pre-fix behaviour (a main-only key written to the SLM) must be flagged."""
    blobs = _blobs()
    assert "VITE_API_TIMEOUT" in blobs["main"] and "VITE_API_TIMEOUT" not in blobs["slm"]
    assert unread_writes({"VITE_API_TIMEOUT": {"main", "slm"}}, blobs) == ["slm:VITE_API_TIMEOUT"]
    legacy = _SCRIPT.read_text(encoding="utf-8").replace("MAIN_ONLY_KEYS=(", "MAIN_ONLY_KEYS=(\n)\nUNUSED=(")
    assert unread_writes(
        written_targets(legacy), blobs
    ), "the guard passed a script that writes main-only keys to the SLM"


def _declared_main_only(text: str) -> set[str]:
    match = _MAIN_ONLY.search(text)
    return set(match.group(1).split()) if match else set()


def test_main_only_keys_are_declared():
    """MAIN_ONLY_KEYS is exactly the mapped keys the SLM app never reads (derived, not pinned)."""
    text = _SCRIPT.read_text(encoding="utf-8")
    blobs = _blobs()
    computed = {k for k in written_targets(text) if not re.search(rf"\b{re.escape(k)}\b", blobs["slm"])}
    assert _declared_main_only(text) == computed, sorted(_declared_main_only(text) ^ computed)


def test_main_only_keys_are_not_read_by_the_slm_app():
    """Converse guard: a key the SLM app reads must not be withheld from it."""
    text = _SCRIPT.read_text(encoding="utf-8")
    slm = _blobs()["slm"]
    declared = _declared_main_only(text)
    assert declared, "parsed no MAIN_ONLY_KEYS; the parser lost the script"
    wrongly = sorted(k for k in declared if re.search(rf"\b{re.escape(k)}\b", slm))
    assert not wrongly, f"MAIN_ONLY_KEYS the SLM app reads (it would stop getting them): {wrongly}"


def _function_body(text: str, name: str) -> str:
    """Source of shell function ``name`` (from its header to the closing brace at column 0)."""
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}", text, re.DOTALL | re.MULTILINE)
    assert match, f"{name}() not found in sync-env.sh"
    return match.group(1)


_ENV_PATH = r"\$\{?(MAIN_ENV|SLM_ENV|env|target|1|FRONTEND_ENVS)\b"
_WRITE_TO_ENV = re.compile(
    rf"(?<!>)>\|?\s*[\"']?{_ENV_PATH}"
    rf"|\btee\b[^\n|;]*{_ENV_PATH}"
    rf"|\bcp\b[^\n|;]*[\"']?{_ENV_PATH}[\"']?\s*(?:$|[;&|])"
    r"|\bsed\s+(?:-[A-Za-z]*i|--in-place)",
    re.MULTILINE,
)


def test_script_writes_a_managed_block_never_truncating_env_files():
    """#18566: autobot-frontend/.env is hand-edited; only the marker block may be rewritten."""
    text = _SCRIPT.read_text(encoding="utf-8")
    assert "# >>> sync-env managed block" in text and "# <<< sync-env managed block" in text
    assert not re.search(r"\bcat\s*>", text), "bare `cat >` truncates the whole .env"
    assert not _WRITE_TO_ENV.search(text.replace(">>", "")), "direct env write"
    assert "mktemp" in text and re.search(r"\bmv\b", text), "the env file must be replaced atomically"
    assert "block_range" in _function_body(text, "check_sync"), "--check must validate the managed block"


def test_write_redirect_regex_catches_every_form():
    """Control: the direct-write detector flags quoted, braced, unquoted and tee forms."""
    for bad in (
        'x > "$MAIN_ENV"',
        'x > "${SLM_ENV}"',
        "x > $env",
        "x > ${target}",
        'x | tee "$MAIN_ENV"',
        "x | tee ${env}",
        'x > "$1"',
        'x >| "$MAIN_ENV"',
        'x >|"$1"',
        'cp "$tmp" "$MAIN_ENV"',
        "cp $tmp $target",
        "sed -i 's/a/b/' x",
        "sed -ni p x",
        "sed --in-place p x",
    ):
        assert _WRITE_TO_ENV.search(bad), bad
    assert not _WRITE_TO_ENV.search('x > "$tmp"')
    assert not _WRITE_TO_ENV.search('cp "$MAIN_ENV" "$tmp"'), "cp FROM an env file is a read"
    assert not _WRITE_TO_ENV.search("sed -n 1p x")
    assert _WRITE_TO_ENV.search('cp x "$MAIN_ENV"\nnext line'), "cp ending at a newline is a write"


def refuses_malformed_markers(block_range_body: str) -> bool:
    """True when ``block_range`` says Malformed, returns 1 and compares the marker order (``-eq 1``)."""
    return "Malformed" in block_range_body and "return 1" in block_range_body and "-eq 1" in block_range_body


def test_script_refuses_malformed_marker_states():
    """A malformed block is refused (exit 1, no write): splice, validate_targets and --check all use block_range."""
    text = _SCRIPT.read_text(encoding="utf-8")
    assert refuses_malformed_markers(_function_body(text, "block_range")), "block_range lost its refusal"
    assert "|| return 1" in _function_body(text, "splice_block") and "block_range" in _function_body(
        text, "splice_block"
    )
    assert "block_range" in _function_body(text, "validate_targets")
    assert "validate_targets ||" in _function_body(text, "sync_env")
    assert "\\r" in _function_body(text, "marker_lines"), "markers must tolerate CRLF"


def test_marker_refusal_detector_contrast():
    """Contrast pair: a body that refuses trips the detector; one that only warns, or never orders, does not."""
    assert refuses_malformed_markers('echo "Malformed"; [[ $b -eq 1 ]] || return 1')
    assert not refuses_malformed_markers('echo "Malformed"; return 0')
    assert not refuses_malformed_markers("[[ $b -eq 1 ]] || return 1")


def installs_atomically(stage: str, install: str) -> bool:
    """True when staging resolves the link and writes a temp file only, and install resolves it and moves."""
    return (
        "readlink -f" in stage
        and "mktemp" in stage
        and "readlink -f" in install
        and "mv -f" in install
        and '> "$tmp"' in stage
        and "mv -f" not in stage
    )


def test_script_installs_atomically_and_fails_closed():
    text = _SCRIPT.read_text(encoding="utf-8")
    stage, install = _function_body(text, "stage_block"), _function_body(text, "install_staged")
    assert installs_atomically(stage, install)
    for body in (stage, install, _function_body(text, "install_blocks")):
        assert not _WRITE_TO_ENV.search(body.replace(">>", "")), "writes through $1 / env path directly"
    assert "chmod --reference" in _function_body(text, "copy_attrs") and "|| return 1" in _function_body(
        text, "copy_attrs"
    )
    assert "trap cleanup EXIT" in text and "INT TERM HUP" in text


def test_atomic_install_detector_contrast():
    """Contrast pair: temp-file staging plus a later mv is accepted; moving during staging is rejected."""
    stage = 'p="$(readlink -f "$1")"; tmp="$(mktemp)"; cat x > "$tmp"'
    install = 'p="$(readlink -f "$1")"; mv -f "$2" "$p"'
    assert installs_atomically(stage, install)
    assert not installs_atomically(stage + '; mv -f "$tmp" "$p"', install)
    assert not installs_atomically(stage, 'cp "$2" "$1"')


def stages_precede_moves(body: str) -> bool:
    """True when exactly two ``stage_block`` calls all come before exactly two ``install_staged`` calls."""
    stages = [m.start() for m in re.finditer(r"\bstage_block\b", body)]
    moves = [m.start() for m in re.finditer(r"\binstall_staged\b", body)]
    return len(stages) == 2 and len(moves) == 2 and max(stages) < min(moves)


def test_install_builds_both_targets_before_moving_either():
    """A late failure must not leave one target updated: every stage_block precedes every install_staged."""
    text = _SCRIPT.read_text(encoding="utf-8")
    body = _function_body(text, "install_blocks")
    assert stages_precede_moves(body), body
    assert 'rm -f "$STAGED_MAIN" "$STAGED_SLM"' in body and "return 1" in body
    cleanup = _function_body(text, "cleanup")
    assert "STAGED_MAIN" in cleanup and "STAGED_SLM" in cleanup, "cleanup must remove both staged files"


def test_staging_order_detector_contrast():
    """Contrast pair: staging both first is accepted; installing between the two stages is rejected."""
    assert stages_precede_moves("stage_block a\nstage_block b\ninstall_staged a\ninstall_staged b")
    assert not stages_precede_moves("stage_block a\ninstall_staged a\nstage_block b\ninstall_staged b")
    assert not stages_precede_moves("stage_block a\ninstall_staged a")


def test_new_env_file_gets_the_named_mode_not_mktemp_0600():
    text = _SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^NEW_ENV_MODE=0\d{3}$", text, re.MULTILINE)
    assert "SYNC_ENV_NEW_MODE" not in text, "no env-var override of the new-file mode"
    attrs = _function_body(text, "copy_attrs")
    assert 'chmod "$NEW_ENV_MODE"' in attrs and attrs.index("NEW_ENV_MODE") < attrs.index("--reference")


def long_functions(text: str) -> dict[str, int]:
    """Shell functions longer than 30 lines, by name."""
    spans = re.finditer(r"^(\w+)\(\) \{\n.*?^\}", text, re.DOTALL | re.MULTILINE)
    return {m.group(1): m.group(0).count("\n") + 1 for m in spans if m.group(0).count("\n") + 1 > 30}


def test_every_shell_function_is_at_most_30_lines():
    """map_key's pre-existing case table is the only exemption."""
    long = long_functions(_SCRIPT.read_text(encoding="utf-8"))
    assert set(long) <= {"map_key"}, long


def test_function_length_detector_contrast():
    """Contrast pair: a 29-line function passes, a 40-line one is reported by name."""
    short = "ok() {\n" + "  :\n" * 27 + "}\n"
    big = "huge() {\n" + "  :\n" * 38 + "}\n"
    assert long_functions(short) == {}
    assert list(long_functions(short + big)) == ["huge"]


def _script_read_roots(text: str) -> tuple[set[str], str]:
    """Suffixes of the script's READ_INCLUDES and its KIT_SRC path."""
    includes = re.search(r"READ_INCLUDES=\((.*?)\)", text, re.DOTALL)
    kit = re.search(r'KIT_SRC="\$PROJECT_ROOT/([^"]+)"', text)
    assert includes and kit, "script lost READ_INCLUDES or KIT_SRC"
    return {"." + m for m in re.findall(r"--include='\*\.(\w+)'", includes.group(1))}, kit.group(1)


def test_script_and_guard_read_the_same_sources():
    """app_reads (pass-through routing) scans src/, the kit and vite.config.* with the guard's suffixes."""
    text = _SCRIPT.read_text(encoding="utf-8")
    suffixes, kit = _script_read_roots(text)
    assert suffixes == _SOURCE_SUFFIXES and kit == _KIT_SRC, (suffixes ^ _SOURCE_SUFFIXES, kit)
    reads = _function_body(text, "app_reads")
    assert '"$1/src"' in reads and '"$KIT_SRC"' in reads and "vite.config.*" in reads
    assert '"${READ_INCLUDES[@]}"' in reads, "app_reads must scan with the declared READ_INCLUDES"
    assert "app_reads" in _function_body(text, "emit_line"), "pass-through keys must route via app_reads"
