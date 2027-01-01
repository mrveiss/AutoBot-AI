# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A service port found with two numbers has ONE home per concept; a re-added copy fails.

Homes are ``PortConfig`` fields in ``autobot_shared/ssot_config.py``; Python readers import them.
A file that cannot import them (the Windows NPU worker bundle, shell, YAML, PowerShell, unit files,
environment templates, the MCP tracker's TypeScript) states the number at each site, and ``PINNED``
holds every site equal to its home -- a non-Python copy pinned by a failing guard counts as derived
(owner ruling, #19343). The two console frontends import the generated ``ssotConstants.ts``.

What the sweep reads (#19487): every tracked file, in any tree and at the repository root, that ends
in one of ``_TEXT_SUFFIXES`` or ``.py``, and every tracked ``.env*`` file. What it does not read:
``docs/``, ``repo_tests/``, test and generated-directory paths (``_NOT_PRODUCTION``), untracked files,
and other file types (Markdown, JSON, TOML, plain text, Dockerfiles, ``.conf``). A pin on a ``.txt``
file still checks its own sites, but the rest of that file is not swept. Findings name file, line and
number only, never the line, so an environment file's content is not printed.

Two checks, each with a contrast test proving it fires:

1. ``PINNED``: every listed copy states its concept's SSOT value at every site its pattern finds,
   and finds at least ``floor`` sites, so a reworded file cannot pass by matching nothing.
2. ``FORBIDDEN``: a number that, outside its home and its pinned SITES, can only be a second
   definition. A pin admits the sites its pattern captures, not its whole file: those are masked
   and the rest of the file is swept like any other. Production Python is read through the AST
   (docstrings are prose and are skipped); other sources are read as text with ``#``/``//``
   comments stripped. A discovered file that cannot be read fails the sweep, never counts as clean.

Concepts: the Windows NPU worker, 8082, separate from the Linux worker's ``npu`` (#19325); the
noVNC web port, ``vnc``, which the browser host serves on the same 6080 as the backend desktop --
the frontend's Playwright default of 6081 was a port no host listens on, now retired (#19327); the
Linux NPU worker, 8081, ``npu`` (#19487).

The tables (``PINNED``, ``FORBIDDEN``, ``KNOWN``) are in ``repo_tests/_service_port_data.py``.
"""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path
from typing import Sequence

import pytest
from repo_tests._paths import repo_root
from repo_tests._pinned_sweep import masked
from repo_tests._reach import declare
from repo_tests._service_port_data import _SSOT_HOME, _WIN, FORBIDDEN, KNOWN, PINNED, Pin

from autobot_shared.paths import scrubbed_git_env
from autobot_shared.ssot_config import PortConfig
from tools.lint import _parse_cache as parse_cache
from tools.lint import check_getenv_ssot_drift  # noqa: F401 -- puts tools/lint on sys.path for the sibling import

from tools.lint import _env_fork_scan as scan_mod  # isort: skip
from tools.lint._scan_helpers import EmptyEnumeration  # isort: skip

_ROOT = repo_root()
#: Literal tables of every SSOT port by design: the hardcoded-value detector's rules (#14316).
_DETECTOR_TABLES = frozenset({"scripts/lib/hardcoded-value-rules.sh"})

_TEXT_SUFFIXES = (".ts", ".js", ".vue", ".sh", ".yml", ".yaml", ".j2", ".ps1", ".iss", ".service")
#: Every tracked environment file and template, at the root and below it (#19487).
_ENV_PATHSPECS = (".env*", "*/.env*")
#: Trees that state port numbers as prose or as test data.
_UNSWEPT_TREES = ("docs/", "repo_tests/")
#: Where the sweep claims to reach. It does not filter the sweep: a new tree or root file is read at
#: once, and the reach declaration's scope check fails until it is named here.
_SCAN_ROOTS = (
    ".claude",
    ".coderabbit.yaml",
    ".env",
    ".github",
    ".mcp",
    ".pre-commit",
    ".semgrep",
    "autobot-backend",
    "autobot-browser-worker",
    "autobot-frontend",
    "autobot-infrastructure",
    "autobot-monitoring",
    "autobot-npu-worker",
    "autobot-plugins",
    "autobot-slm-backend",
    "autobot-slm-frontend",
    "autobot-tts-worker",
    "autobot_shared",
    "check-grafana-health.sh",
    "codecov.yml",
    "cognition_seed.yaml",
    "conftest.py",
    "data/",
    "debug/",
    "docker",
    "install.sh",
    "libs",
    "main.py",
    "pipeline-scripts",
    "plugins",
    "run_agent.sh",
    "scripts",
    "security/",
    "site/",
    "sync-frontend.sh",
    "tools",
    "verify_causal_extractor.py",
)
_NOT_PRODUCTION = re.compile(r"(_test\.py$|(^|/)test_[^/]*\.py$|/tests?/|/__tests__/|\.spec\.|\.test\.|/generated/)")
#: Stories are sample data, so a live number may stand in one -- but a RETIRED number may not (#19429).
_STORY = re.compile(r"\.stories\.")
_COMMENT = re.compile(r"(^|[ \t])(#|//).*$|^[ \t]*(/\*|\*).*$", re.MULTILINE)
#: A port as a whole number: not part of a longer one, a version (1.6081) or an issue ref (#6081).
_WORD = r"(?<![\d.#]){}(?!\d)"


def ssot_port(field: str) -> int:
    """The declared default of ``PortConfig.<field>`` -- the home every copy is held to."""
    return int(PortConfig.model_fields[field].default)


def _production(rel: str) -> bool:
    return not rel.startswith(_UNSWEPT_TREES) and not _NOT_PRODUCTION.search(rel)


def _scanned_files(root: Path) -> list[str]:
    """Tracked production Python, text sources and environment files; ``[]`` on an empty tree."""
    try:
        paths = scan_mod.tracked_paths(root, "*.py", *(f"*{s}" for s in _TEXT_SUFFIXES), *_ENV_PATHSPECS)
    except EmptyEnumeration:
        return []
    return sorted(rel for rel in paths if _production(rel))


FILES = declare(
    "service-port-homes-scan",
    discover=_scanned_files,
    growth=150,
    what="production python, text sources and environment files swept for a second definition of a service port",
    roots=_SCAN_ROOTS,
)


def pin_violations(pin: Pin, text: str, value: int) -> list[str]:
    """Each site in *text* that states a number other than *value*, or a shortfall below the floor."""
    found = [m for m in re.finditer(pin.pattern, text, re.MULTILINE)]
    out = [
        f"{pin.rel}:{text.count(chr(10), 0, m.start(1)) + 1}: states {m.group(1)}, home says {value} "
        f"(PortConfig.{pin.field})"
        for m in found
        if int(m.group(1)) != value
    ]
    if len(found) < pin.floor:
        out.append(f"{pin.rel}: pattern found {len(found)} site(s), floor {pin.floor} -- reworded or moved?")
    return out


def _docstrings(tree: ast.Module) -> set[int]:
    holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    return {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, holders) and node.body and isinstance(node.body[0], ast.Expr)
    }


def _python_sites(source: str, value: int, rel: str = "<source>") -> list[int]:
    """Lines of each non-docstring int or string constant stating *value*."""
    try:
        tree = parse_cache.parse(source, filename=rel)
    except SyntaxError as exc:  # name the file: a bare SyntaxError would hide which one broke the sweep
        raise AssertionError(f"{rel}: swept but does not parse ({exc.msg}, line {exc.lineno})") from exc
    word = re.compile(_WORD.format(value))
    prose = _docstrings(tree)
    lines = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or id(node) in prose or isinstance(node.value, bool):
            continue
        if node.value == value or (isinstance(node.value, str) and word.search(node.value)):
            lines.append(node.lineno)
    return lines


def _text_sites(text: str, value: int) -> list[int]:
    """Lines stating *value* in a non-Python source, comments stripped."""
    code = _COMMENT.sub("", text)
    word = re.compile(_WORD.format(value))
    return [code.count("\n", 0, m.start()) + 1 for m in word.finditer(code)]


def sites(rel: str, text: str, value: int) -> list[int]:
    """Where *rel* states *value* as code, whatever its language."""
    return _python_sites(text, value, rel) if rel.endswith(".py") else _text_sites(text, value)


def _homes(number: int) -> set[str]:
    """Where *number* may stand: its field's home and pins -- none at all for a retired number."""
    field = FORBIDDEN[number]
    if ssot_port(field) != number:
        return set()
    return {_SSOT_HOME} | {pin.rel for pin in PINNED if pin.field == field}


def _unpinned(rel: str, text: str, number: int) -> str:
    """*text* with the sites *rel*'s pins hold at *number* masked; any other statement remains."""
    for pin in PINNED:
        if pin.rel == rel and ssot_port(pin.field) == number:
            text = masked(text, pin.pattern)
    return text


def forbidden_sites(number: int, sources: dict[str, str], known_table: dict | None = None) -> list[str]:
    """Every statement of a FORBIDDEN number outside its home and pinned sites, beyond its KNOWN count.

    Only the SSOT home (for a live number) and the detector tables are exempt as whole files.
    """
    retired, known, out = not _homes(number), (KNOWN if known_table is None else known_table).get(number, {}), []
    exempt = _DETECTOR_TABLES | (set() if retired else {_SSOT_HOME})
    for rel, text in sorted(sources.items()):
        if rel in exempt or (bool(_STORY.search(rel)) and not retired):
            continue
        lines = sites(rel, _unpinned(rel, text, number), number)
        if len(lines) > known.get(rel, (0, ""))[0]:
            out += [f"{rel}:{line}: {number} -- read PortConfig.{FORBIDDEN[number]}" for line in lines]
    return out


def _read(rel: str) -> str:
    """Lenient, for the pin check only: a missing pin file reads empty and fails its floor there."""
    try:
        return (_ROOT / rel).read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""


def read_sources(root: Path, paths: Sequence[str]) -> dict[str, str]:
    """The text of every discovered path; one that cannot be read fails the sweep, never reads as clean."""
    out = {}
    for rel in paths:
        try:
            out[rel] = (root / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:  # its repr carries the whole byte string; name the spot instead
            raise AssertionError(
                f"{rel}: discovered but unreadable (not UTF-8 at byte {exc.start}: {exc.reason})"
            ) from exc
        except OSError as exc:
            raise AssertionError(f"{rel}: discovered but unreadable ({type(exc).__name__}: {exc.strerror})") from exc
    return out


def _sources() -> dict[str, str]:
    return read_sources(_ROOT, FILES.examined(_ROOT))


def test_every_pinned_copy_states_its_home() -> None:
    bad = [v for pin in PINNED for v in pin_violations(pin, _read(pin.rel), ssot_port(pin.field))]
    assert bad == [], "\n".join(bad)


def test_no_forbidden_number_outside_its_homes() -> None:
    sources = _sources()
    # 8015 files on 2027-01-01 (#19487), 7135 before the sweep was widened: the floor sits between the two.
    assert len(sources) >= 7500, f"the sweep read {len(sources)} files -- a clean result would be blind"
    missing = [pin.rel for pin in PINNED if pin.rel.endswith(".py") and pin.rel not in sources]
    assert missing == [], f"the sweep never reached the in-bundle homes {missing}"
    found = [f for number in FORBIDDEN for f in forbidden_sites(number, sources)]
    assert found == [], f"checked {len(sources)} files:\n" + "\n".join(found)


def stale_known(sources: dict[str, str], known_table: dict = KNOWN) -> list[str]:
    """Each KNOWN entry whose file now states its number fewer times than recorded."""
    return [
        f"{rel}: known {count}, states {len(sites(rel, _unpinned(rel, sources.get(rel, ''), number), number))}"
        for number, entries in known_table.items()
        for rel, (count, _) in entries.items()
        if len(sites(rel, _unpinned(rel, sources.get(rel, ""), number), number)) < count
    ]


def test_the_known_counts_only_shrink() -> None:
    stale = stale_known(_sources())
    assert stale == [], f"{stale} -- lower the KNOWN count, or delete the entry at zero"


def test_the_known_allowance_holds_at_its_count_and_fails_one_above() -> None:
    known = {8082: {"x/fix.sh": (2, "names the bad value it removes")}}
    at_count = {"x/fix.sh": "A=8082\nB=8082\n"}
    assert forbidden_sites(8082, at_count, known) == []
    assert len(forbidden_sites(8082, {"x/fix.sh": "A=8082\nB=8082\nC=8082\n"}, known)) == 3


def test_a_known_count_above_the_real_sites_is_stale() -> None:
    known = {8082: {"x/fix.sh": (3, "names the bad value it removes")}}
    assert stale_known({"x/fix.sh": "A=8082\n"}, known) == ["x/fix.sh: known 3, states 1"]


def test_an_unpinned_retired_port_in_env_example_is_reported() -> None:
    assert _production(".env.example")
    text = "AUTOBOT_VNC_PORT=6080\nSOME_OTHER_VNC=6081\n"
    assert [f.split(":")[1] for f in forbidden_sites(6081, {".env.example": text})] == ["2"]


def test_a_python_file_that_does_not_parse_is_named() -> None:
    with pytest.raises(AssertionError, match=r"x/broken\.py: swept but does not parse"):
        sites("x/broken.py", "def f(:\n", 8082)


def test_a_pinned_copy_that_drifts_is_caught() -> None:
    pin = Pin("npu_windows", "x/check-health.ps1", r"\[int\]\$Port = (\d+)", 1)
    assert pin_violations(pin, "    [int]$Port = 8082\n", 8082) == []
    assert pin_violations(pin, "    [int]$Port = 8081\n", 8082) == [
        "x/check-health.ps1:1: states 8081, home says 8082 (PortConfig.npu_windows)"
    ]
    assert pin_violations(pin, "    $Port = 8082\n", 8082), "a reworded site must fail the floor, not pass"


def test_the_novnc_pin_reads_the_whole_value() -> None:
    """YAML reads ``6080_0`` as 60800, so a pin that stops at the digits would pass it."""
    (pin,) = [p for p in PINNED if p.rel.endswith("group_vars/all.yml")]
    assert pin_violations(pin, "novnc_port: 6080\n", 6080) == []
    assert pin_violations(pin, "novnc_port: 6080_0\n", 6080)


def test_a_re_added_copy_is_caught_in_each_language() -> None:
    assert sites("a.py", 'DEFAULT = 8082\nURL = f"http://localhost:8082"\n', 8082) == [1, 2]
    assert sites("a.py", '"""Listens on 8082."""\n# 8082 in a comment\n', 8082) == []
    assert sites("a.ps1", "$p = 8082 # the worker\n# port 8082\n", 8082) == [1]
    assert sites("a.ts", "const P = '18082' // 8082\n", 8082) == []
    found = forbidden_sites(8082, {"autobot-backend/x.py": "PORT = 8082\n"})
    assert found == ["autobot-backend/x.py:1: 8082 -- read PortConfig.npu_windows"]
    assert sites("a.ts", " * Extracted (issue #6081).\n/* 6081 */\n", 6081) == []
    assert sites("a.ts", "\n  /** doc */\nport: 8082\n", 8082) == [3], "stripping a comment must not shift lines"


def test_a_second_site_in_a_pinned_file_is_caught() -> None:
    # A pin admits its own site, not its file: the pinned copy alone passes, one extra fails.
    rel = f"{_WIN}/app/utils/config_bootstrap.py"
    pinned = "DEFAULT_WORKER_PORT = 8082\n"
    assert forbidden_sites(8082, {rel: pinned}) == []
    assert forbidden_sites(8082, {rel: pinned + "X = 8082\n"}) == [f"{rel}:2: 8082 -- read PortConfig.npu_windows"]
    assert forbidden_sites(8082, {_SSOT_HOME: pinned + "X = 8082\n"}) == [], "the SSOT home is exempt whole"


def test_masking_blanks_only_the_pinned_capture() -> None:
    text = "DEFAULT_WORKER_PORT = 8082\nOTHER = 8082\n"
    assert masked(text, r"^DEFAULT_WORKER_PORT = (\d+)$") == "DEFAULT_WORKER_PORT = ____\nOTHER = 8082\n"


def test_an_unreadable_discovered_file_fails_the_sweep(tmp_path: Path) -> None:
    (tmp_path / "ok.sh").write_text("P=1\n", encoding="utf-8")
    (tmp_path / "bad.sh").write_bytes(b"P=\xff\xfe\n")
    assert read_sources(tmp_path, ["ok.sh"]) == {"ok.sh": "P=1\n"}
    with pytest.raises(AssertionError, match=r"bad.sh: discovered but unreadable \(not UTF-8 at byte 2") as caught:
        read_sources(tmp_path, ["ok.sh", "bad.sh"])
    assert "\\xff" not in str(caught.value), "the message names the spot, never dumps the bytes"


def test_a_retired_number_has_no_home() -> None:
    assert _homes(6081) == set(), "6081 is served by no host; nothing may state it"
    found = forbidden_sites(
        6081, {"autobot-frontend/src/config/x.ts": "port: getEnvPositiveInt(import.meta.env, 'P', 6081),\n"}
    )
    assert found == ["autobot-frontend/src/config/x.ts:1: 6081 -- read PortConfig.vnc"]


def test_a_retired_number_is_caught_in_a_story_but_a_live_one_is_not() -> None:
    story = "autobot-frontend/src/components/x.stories.ts"
    assert forbidden_sites(6081, {story: "vnc_port: 6081,\n"}) == [f"{story}:1: 6081 -- read PortConfig.vnc"]
    assert forbidden_sites(8082, {story: "port: 8082,\n"}) == []


@pytest.mark.parametrize(
    ("number", "planted"),
    [(8081, "NPU_PORT = 8081\n"), (6080, 'PORT = os.getenv("AUTOBOT_VNC_PORT", "6080")\n')],
)
def test_a_planted_live_port_default_fails_and_a_pinned_copy_passes(number, planted) -> None:
    """#19487: neither number was swept, so a new copy of the Linux worker's or the noVNC port passed."""
    assert forbidden_sites(number, {"autobot-backend/x.py": planted}) == [
        f"autobot-backend/x.py:1: {number} -- read PortConfig.{FORBIDDEN[number]}"
    ]
    rel = "autobot-infrastructure/shared/scripts/lib/ssot-config.sh"
    name = "AUTOBOT_NPU_WORKER_PORT" if number == 8081 else "AUTOBOT_VNC_PORT"
    assert forbidden_sites(number, {rel: f': "${{{name}:={number}}}"\n'}) == []


def test_a_known_site_removed_from_a_pinned_file_is_stale() -> None:
    """The pinned site must not stand in for the known one."""
    rel = ".env.example"
    known = {8081: {rel: (1, "a second, unpinned statement")}}
    assert stale_known({rel: "AUTOBOT_NPU_WORKER_PORT=8081\n"}, known) == [f"{rel}: known 1, states 0"]


#: One path of each kind the sweep did not reach before #19487, with a port stated in it.
_NEWLY_SWEPT = {
    "autobot-slm-frontend/src/views/X.vue": "  port: 8081,\n",
    "autobot-tts-worker/x.py": "PORT = 8081\n",
    "run_x.sh": "curl http://localhost:8081/health\n",
    "autobot-x/templates/x.service": "    --port 8081 \\\n",
    ".env.x": "AUTOBOT_NPU_WORKER_PORT=8081\n",
    "autobot-x/.env.example": "VITE_NPU_WORKER_PORT=8081\n",
}


def test_a_planted_number_in_each_newly_swept_kind_is_found(tmp_path: Path) -> None:
    unswept = {"docs/x.sh": "P=8081\n", "repo_tests/x.py": "P = 8081\n", "a/tests/x.sh": "P=8081\n"}
    for rel, text in {**_NEWLY_SWEPT, **unswept}.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    for command in (["git", "init", "-q"], ["git", "add", "-A", "-f"]):
        subprocess.run(command, cwd=tmp_path, check=True, env=scrubbed_git_env())
    found = _scanned_files(tmp_path)
    assert found == sorted(_NEWLY_SWEPT)
    reported = forbidden_sites(8081, read_sources(tmp_path, found), {})
    assert reported == [f"{rel}:1: 8081 -- read PortConfig.npu" for rel in sorted(_NEWLY_SWEPT)]


@pytest.mark.parametrize(
    ("rel", "pinned"),
    [
        ("run_agent.sh", "if curl -sf http://localhost:8081/health; then\n"),
        ("autobot-infrastructure/autobot-npu-worker/templates/autobot-npu-worker.service", "    --port 8081 \\\n"),
        (".env.base", "AUTOBOT_NPU_WORKER_PORT=8081\n"),
        (".env.localhost", "AUTOBOT_NPU_WORKER_URL=http://worker:8081\n"),
        ("autobot-slm-frontend/src/types/_generated/ssotConstants.ts", "  npu: 8081,\n"),
    ],
)
def test_the_newly_pinned_site_passes_and_a_second_one_fails(rel: str, pinned: str) -> None:
    assert forbidden_sites(8081, {rel: pinned}) == []
    assert forbidden_sites(8081, {rel: pinned + "OTHER=8081\n"}) == [f"{rel}:2: 8081 -- read PortConfig.npu"]
    (pin,) = [p for p in PINNED if p.rel == rel and p.field == "npu"]
    assert pin_violations(pin, pinned.replace("8081", "8099"), 8081), "a drifted copy must fail"
