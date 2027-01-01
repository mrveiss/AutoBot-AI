# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""
Path validation utility (#1721).

Prevents path traversal attacks by ensuring resolved paths stay within
allowed directories.  Used wherever user-supplied file paths appear in
API endpoints.

Usage:
    from autobot_shared.security.path_validator import validate_path

    safe = validate_path(user_input, allowed_roots=["/opt/autobot/data"])
"""

from __future__ import annotations

import os
import unicodedata
import urllib.parse
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Sequence

from autobot_shared.fleet_constants import FLEET_INSTALL_ROOT
from autobot_shared.paths import project_root

# #15238: no `/tmp` here. It is world-writable and shared with every other
# process on the host, so an unprivileged local process can plant a file
# there for any endpoint that falls back to this default to read back.
# Every caller must state the root it actually means; there is no safe
# universal fallback.
_DEFAULT_ALLOWED_ROOTS: tuple[str, ...] = (FLEET_INSTALL_ROOT,)

#: Call sites that mean "inside the AutoBot project" — the common case for
#: request handlers analyzing this codebase — import this alongside
#: ``validate_path`` instead of hand-rolling `/opt/autobot` or reaching for
#: the (deliberately narrow) default. Centralised so a grandfathered,
#: line-frozen call site can add it via its *existing* import line (#15238).
PROJECT_ALLOWED_ROOTS: tuple[str, ...] = (str(project_root()),)

#: The directory, under the project root's ``data``, that holds AutoBot's own checkouts of registered code
#: sources, one per source id. ``SKIP_DIRS`` carries the same name, so a scan of a parent leaves them out.
CODE_SOURCES_DIR_NAME = "code-sources"


def code_sources_base() -> Path:
    """Where AutoBot keeps its own checkout of each registered code source."""
    return project_root() / "data" / CODE_SOURCES_DIR_NAME


# Characters rejected outright in sandbox-relative user paths (Issue #326).
# Single source of truth for the sandbox resolver shared by files.py and
# sandbox_files.py (#11844).
SANDBOX_INVALID_PATH_CHARACTERS: frozenset[str] = frozenset({"<", ">", ":", '"', "|", "?", "*"})


class SandboxPathError(ValueError):
    """A sandbox-relative path failed validation (#11844).

    Carries the exact user-facing message so callers can surface it
    verbatim (e.g. as a FastAPI ``HTTPException`` detail) without
    re-deriving wording.
    """


#: Decode-loop cap for :func:`_canonicalize`. ``os.path.realpath`` never
#: decodes anything itself, so a percent-encoded ``..`` only *looks* like a
#: harmless literal filename to it. 8 rounds is deep enough for any encoding
#: depth seen in practice while bounding a pathological input.
_MAX_DECODE_ROUNDS = 8


def _canonicalize(path: str) -> str:
    """Fully percent-decode (to a fixed point) and NFKC-normalize *path*.

    ``os.path.realpath`` performs neither percent-decoding nor Unicode
    normalization. Left alone, a disguised ``..`` — percent-encoded to any
    depth, or spelled with a Unicode confusable such as ``﹒`` SMALL FULL
    STOP or ``‥`` TWO DOT LEADER — never becomes a real ``..`` and stays an
    inert, nonexistent literal filename. That is not itself an escape (it
    can't resolve past the caller's cwd), but a denylist that rejects the
    raw/partially-decoded string on sight is wrong in the other direction:
    it also rejects a legitimate in-bounds ``a/../b`` and a real file
    literally named ``notes..final.txt`` (#14050).

    Canonicalizing *before* the single containment check — rather than
    denylisting the raw string — makes containment the sole authority: a
    genuinely disguised traversal becomes a real ``..`` that resolves (and
    is rejected if it escapes), while in-bounds ``..`` usage resolves and is
    accepted, exactly as plain ``os.path.realpath`` already handles a
    literal ``..`` today. Callers must resolve and operate on this same
    canonical string — checking one representation and opening a different,
    still-encoded one would reintroduce the gap.
    """
    decoded = path
    for _ in range(_MAX_DECODE_ROUNDS):
        next_decoded = urllib.parse.unquote(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded
    return unicodedata.normalize("NFKC", decoded)


#: For a caller that also judges the names a path was asked by (#23641): the same string :func:`validate_path` resolves.
canonicalize_path = _canonicalize


def validate_path(
    user_path: str,
    allowed_roots: Sequence[str] | None = None,
    *,
    must_exist: bool = False,
) -> Path:
    """Resolve *user_path* and verify it falls under an allowed root.

    Parameters
    ----------
    user_path:
        The raw, potentially untrusted path string.
    allowed_roots:
        Directories the resolved path must be a child of.
        Falls back to ``_DEFAULT_ALLOWED_ROOTS`` when *None*.
    must_exist:
        When *True*, additionally require the resolved path to exist on
        disk.

    Returns
    -------
    pathlib.Path
        The resolved, validated path.

    Raises
    ------
    ValueError
        If the path escapes all allowed roots, contains null bytes
        (including one smuggled in via percent-encoding), or (when
        *must_exist*) does not exist.
    """
    if not user_path or "\x00" in user_path:
        raise ValueError("Invalid path: empty or contains null bytes")

    # #14050: canonicalize (decode + normalize) *before* resolving, then let
    # the containment check below be the sole authority — see _canonicalize
    # for why a denylist on the raw string is wrong. The resolved path
    # returned is derived from this same canonical string, so a caller's
    # actual file operation and this check never see different strings.
    canonical = _canonicalize(user_path)
    if "\x00" in canonical:
        raise ValueError("Invalid path: empty or contains null bytes")

    roots = tuple(allowed_roots) if allowed_roots is not None else _DEFAULT_ALLOWED_ROOTS

    resolved = Path(os.path.realpath(canonical))

    for root in roots:
        root_resolved = Path(os.path.realpath(root))
        try:
            resolved.relative_to(root_resolved)
        except ValueError:
            continue
        # Path is within this root — check existence if required
        if must_exist and not resolved.exists():
            raise ValueError("Path does not exist")
        return resolved

    raise ValueError("Path is outside allowed directories")


def enters_code_sources(path: str | Path, root: str | Path) -> bool:
    """True when *path* lies in the managed checkouts although *root* does not (#12358).

    Each checkout under :func:`code_sources_base` belongs to one code source, which has its own owner. A
    root above them (the project root) therefore does not authorise a path inside one of them; a root that
    is itself a checkout does.
    """
    base = os.path.realpath(code_sources_base())
    return Path(os.path.realpath(path)).is_relative_to(base) and not Path(os.path.realpath(root)).is_relative_to(base)


def stays_in_root(path: str | Path, root: str | Path) -> bool:
    """True when the real *path* is inside the real *root* and in no managed checkout that *root* is not (#12358).

    For a path a walk or a glob produced: a ``..`` in the pattern or a link in the tree can lead out of the
    root although the path still starts with it.
    """
    inside = Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root))
    return inside and not enters_code_sources(path, root)


def opens_as_named(path: str | Path) -> bool:
    """True when *path*, and what it links to, keep their spelling when :func:`validate_path` reads them (#12358).

    For a name found on disk that is later opened through :func:`validate_path`: the name is compared in the
    form it is opened in.
    """
    return all(canonicalize_path(name) == name for name in (str(path), os.path.realpath(path)))


def opens_within(path: str | Path, root: str | Path | None) -> bool:
    """True when the file at *path* is still the one its name says, inside *root* (#12358).

    *root* is the real directory the file was found in. With no root to hand (``None``), *path* must be its own
    real path.
    """
    if root is None:
        return os.path.realpath(path) == str(path)
    return os.path.realpath(root) == str(root) and opens_as_named(path) and stays_in_root(path, root)


def validate_source_path(user_path: str, root: str | Path, *, opened_as_sent: bool = False) -> Path:
    """:func:`validate_path` under one source's *root*, without the checkouts of other sources (#12358).

    With *opened_as_sent* the caller goes on to open *user_path* itself, so that spelling must stay in *root* too.
    """
    resolved = validate_path(user_path, allowed_roots=[str(root)])
    if enters_code_sources(resolved, root) or (opened_as_sent and not stays_in_root(user_path, root)):
        raise ValueError("Path is outside allowed directories")
    return resolved


def validate_project_path(user_path: str, *, must_exist: bool = False) -> Path:
    """:func:`validate_path` under the project root, without the managed source checkouts (#12358).

    A request that names a path has no source to authorise, so it may not name a source's checkout.
    """
    resolved = validate_path(user_path, PROJECT_ALLOWED_ROOTS, must_exist=must_exist)
    if enters_code_sources(resolved, project_root()):
        raise ValueError("Path is outside allowed directories")
    return resolved


def validate_relative_path(
    user_segment: str,
    base_dir: str | Path,
    *,
    must_exist: bool = False,
) -> Path:
    """Join *user_segment* onto *base_dir* and verify no escape.

    Designed for the common pattern where a user supplies a filename
    or relative sub-path that should stay under a known directory.

    Parameters
    ----------
    user_segment:
        User-supplied path component (filename, sub-path).
    base_dir:
        Trusted root directory the result must remain within.
    must_exist:
        When *True*, require the resolved path to exist on disk.

    Returns
    -------
    pathlib.Path
        The resolved, validated path.

    Raises
    ------
    ValueError
        If the resolved path escapes *base_dir*, contains null
        bytes, or (when *must_exist*) does not exist.
    """
    if not user_segment or "\x00" in user_segment:
        raise ValueError("Invalid path segment: empty or contains null bytes")

    # Reject the shapes that can escape BEFORE building the path expression
    # (#15786). The containment check below is the real barrier and stays; this
    # is defence in depth plus an honest answer to a specific criticism.
    #
    # `base / "/etc/passwd"` discards `base` entirely -- that is pathlib's
    # documented behaviour for an absolute right-hand side, not a bug -- so an
    # absolute segment never had anything to do with *this* base directory and
    # saying "traversal detected" after the fact describes it less accurately
    # than refusing it up front. `..` is the same: a caller that means a file
    # under `base` never needs to walk out of it.
    #
    # It also moves the sanitisation to where a reader (and a static analyser)
    # expects it: `py/path-injection` flags line ~198 because the check is a
    # post-condition on the sink rather than a pre-condition on the input. The
    # code was already safe; it now says so in the order the reader reads.
    candidate = PurePosixPath(str(user_segment).replace("\\", "/"))
    if candidate.is_absolute() or str(user_segment).startswith("/"):
        # Keeps the "Path traversal detected" prefix the existing contract
        # matches on (path_validator_test.py:293), with the detail made
        # accurate: pathlib discards the base for an absolute right-hand side,
        # so nothing traversed out -- the base was never involved.
        raise ValueError("Path traversal detected: segment is absolute, so the base directory is discarded")
    if ".." in candidate.parts:
        raise ValueError("Path traversal detected: segment contains a parent reference")
    # A drive qualifier is absolute to Windows and invisible to PurePosixPath:
    # `PurePosixPath("C:/x").is_absolute()` is False, so the check above lets it
    # through. On this platform `base / "C:/x"` merely creates an oddly named
    # directory inside the base, but this validator lives in `autobot_shared` and
    # its contract is "stays under base" without a platform qualifier -- on
    # Windows the same join escapes outright. Drive-relative `C:x` is included:
    # it is the same qualifier without a separator.
    if PureWindowsPath(str(user_segment)).drive:
        raise ValueError("Path traversal detected: segment carries a drive qualifier")

    # The containment test is a string-prefix check on the realpath of the joined path, the
    # shape static analysers model as a path sanitiser (#20611). It also catches a SYMLINK
    # inside the base that points out of it, which resolves only after `realpath`.
    base_str = os.path.realpath(str(base_dir))
    resolved_str = os.path.realpath(os.path.join(base_str, str(user_segment)))
    if resolved_str == base_str:
        resolved = Path(base_str)
    elif not resolved_str.startswith(base_str.rstrip(os.sep) + os.sep):
        raise ValueError("Path traversal detected: segment escapes base directory")
    else:
        resolved = Path(resolved_str)

    if must_exist and not resolved.exists():
        raise ValueError(f"Path does not exist: {resolved}")

    return resolved


def require_path_string(value: object, *, context: str) -> str:
    """Reject anything that is not a real path — str or Path (#14217).

    A sanitizer that stringifies whatever it is handed — an object's
    ``repr()``, or (in tests) a ``MagicMock`` whose default ``__fspath__``
    embeds ``/`` separators — turns junk into a real, creatable directory
    tree the moment it reaches ``Path()`` / ``os.makedirs``. ``Path()``
    itself never raises for such a value; it happily calls
    ``os.fspath()`` and returns a multi-component path. Call this at the
    boundary, *before* the value is used as a path, so a malformed or
    unmocked config value is rejected loudly instead of silently promoted
    into a nested directory on disk.

    ``str`` and ``Path`` are both accepted — pydantic ``BaseSettings``
    fields typed ``Path`` (e.g. ``settings.backup_dir``) already coerce a
    genuine config value to ``Path`` before this ever runs, and that is a
    legitimate path, not junk. Anything else (a ``MagicMock``, an int, an
    arbitrary object) is rejected.

    Parameters
    ----------
    value:
        The candidate path value, straight from config or a caller.
    context:
        Human-readable origin of *value*, included in the raised error so
        it points at the misconfigured setting or call site.

    Returns
    -------
    str
        *value* as a ``str``, once validated.

    Raises
    ------
    TypeError
        If *value* is neither a ``str`` nor a ``Path``.
    ValueError
        If *value* is empty or contains a null byte.
    """
    if isinstance(value, Path):
        value = str(value)
    if not isinstance(value, str):
        raise TypeError(f"{context}: expected a str or Path, got {type(value).__name__} instead")
    if not value or "\x00" in value:
        raise ValueError(f"{context}: path is empty or contains a null byte")
    return value


def resolve_within_sandbox(path: str, root: Path) -> Path:
    """Strip, reject traversal, and resolve *path* under *root* (#11844).

    Single shared sandbox resolver for the file-management APIs. ``''`` and
    ``'/'`` (and ``'//'``) address the sandbox root itself and return *root*
    unchanged: historically these stripped to an empty segment that
    :func:`validate_relative_path` rejected, surfacing a misleading "outside
    sandbox" error and making the root unlistable for every endpoint (#11823).
    All other input is checked for traversal (``..``, leading ``/``, ``~``,
    invalid characters, and URL-encoded traversal) before resolution.

    Parameters
    ----------
    path:
        Raw, user-supplied sandbox-relative path.
    root:
        Trusted sandbox root the result must remain within.

    Returns
    -------
    pathlib.Path
        The resolved path (``root`` for the root-addressing cases).

    Raises
    ------
    SandboxPathError
        On any traversal / escape attempt. The message is safe to surface
        verbatim to the caller.
    """
    if not path:
        return root

    clean_path = path.strip("/")

    # "/" (and "//") address the sandbox root; after stripping they collapse
    # to "", which validate_relative_path rejects as an empty segment (#11823).
    if not clean_path:
        return root

    if (
        ".." in clean_path
        or clean_path.startswith("/")
        or "~" in clean_path
        or any(char in clean_path for char in SANDBOX_INVALID_PATH_CHARACTERS)
    ):
        raise SandboxPathError("Invalid path: path traversal not allowed")

    # Unlike validate_path, this sandbox intentionally forbids *any* '..'
    # reference — in-bounds or not. Every caller addresses a single flat
    # file-management root with no legitimate reason to navigate above it,
    # so (unlike validate_path) a denylist is the correct design here; it
    # just needs to canonicalize to the same standard validate_path does.
    # #14050: shares _canonicalize with validate_path so a double-encoded
    # (%252e%252e) or Unicode-confusable (﹒﹒, ‥) traversal can't slip past
    # this resolver either — the single-pass unquote() this replaced only
    # caught one level of percent-encoding.
    canonical = _canonicalize(clean_path)
    if ".." in canonical or canonical.startswith("/"):
        raise SandboxPathError("Invalid path: encoded traversal not allowed")

    try:
        return validate_relative_path(clean_path, root)
    except ValueError:
        raise SandboxPathError("Path outside sandbox not allowed")
