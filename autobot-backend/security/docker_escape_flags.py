# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
"""#22844: token-based docker escape flags and root-equivalent bind mounts (never raw substrings)."""

import posixpath
import re
from typing import List, Optional

_HOST_NS_FLAGS = frozenset({"--pid", "--ipc", "--uts", "--userns", "--network", "--net", "--cgroupns"})
_UNCONFINED_RE = re.compile(
    r"^(?:(?:seccomp|apparmor|systempaths)[=:]unconfined|label[=:]disable|label[=:]type[=:]spc_t)$", re.I
)
# Host paths that are root-equivalent; /var, /var/run and /run are ancestors of the docker socket.
_FORBIDDEN_PREFIXES = ("/proc", "/sys", "/dev", "/var/run/docker.sock", "/run/docker.sock", "/var/lib/docker")
_FORBIDDEN_EXACT = frozenset({"/etc", "/root"})  # exact only: /etc/localtime stays allowed
_FORBIDDEN_ANCESTORS = frozenset({"/", "/var", "/var/lib", "/var/run", "/run"})


def _flag_value(tok: str, nxt: Optional[str], name: str) -> Optional[str]:
    """Value of ``name`` as ``name value`` or ``name=value`` ("" if absent), None if tok is not it."""
    if tok == name:
        return nxt or ""
    if tok.startswith(name + "="):
        return tok[len(name) + 1 :]
    return None


def _written(tok: str, name: str, val: str) -> str:
    """The flag as the user wrote it: ``tok`` itself for ``name=value``, ``name value`` when spaced."""
    return f"{name} {val}".strip() if tok == name else tok


def _one_flag(tok: str, nxt: Optional[str]) -> Optional[str]:
    if tok == "--privileged" or tok.startswith("--privileged="):
        return tok
    for name in ("--cap-add", "--device"):
        val = _flag_value(tok, nxt, name)
        if val is not None:
            return _written(tok, name, val)
    for name in _HOST_NS_FLAGS:
        val = _flag_value(tok, nxt, name)
        if (val or "").lower() == "host":
            return _written(tok, name, val or "")
    opt = _flag_value(tok, nxt, "--security-opt")
    if opt is not None and _UNCONFINED_RE.match(opt):
        return _written(tok, "--security-opt", opt)
    return None


def escape_flag_findings(tokens: List[str]) -> List[str]:
    """Privilege / namespace / device / security-opt escape flags, spaced or ``=`` form."""
    nxts = tokens[2:] + [None, None]
    pairs = zip(tokens[1:], nxts)
    return [hit for hit in (_one_flag(tok, nxt) for tok, nxt in pairs) if hit]


def _forbidden_host(path: str) -> bool:
    """True when a normalised absolute host path is root-equivalent (or an ancestor of one)."""
    if not path.startswith("/"):
        return False  # a named volume, not a host path
    norm = "/" + posixpath.normpath(path).lstrip("/")
    if norm in _FORBIDDEN_ANCESTORS or norm in _FORBIDDEN_EXACT:
        return True
    return any(norm == p or norm.startswith(p + "/") for p in _FORBIDDEN_PREFIXES)


def _short_volume(tok: str, nxt: Optional[str]) -> Optional[tuple]:
    """``-v`` inside a short-option cluster (``-v X``, ``-v=X``, ``-vX``, ``-itv X``), linear scan."""
    if len(tok) < 2 or tok[0] != "-" or tok[1] == "-":
        return None
    cluster = tok[1:]
    idx = cluster.find("v")
    if idx < 0 or not (cluster[:idx].isalpha() or idx == 0):
        return None
    rest = cluster[idx + 1 :]
    if not rest:
        return tok + " ", nxt or ""
    spec = rest[1:] if rest[0] == "=" else rest
    return tok[: len(tok) - len(spec)], spec


def _volume_spec(tok: str, nxt: Optional[str]) -> Optional[tuple]:
    """``(prefix, spec)`` as written when tok is a volume flag in any spelling, else None."""
    val = _flag_value(tok, nxt, "--volume")
    if val is not None:
        return (tok + " " if tok == "--volume" else tok[: len(tok) - len(val)]), val
    return _short_volume(tok, nxt)


def _mount_sources(spec: str) -> List[str]:
    """Every src/source value (docker uses the last) and every volume-opt device= value."""
    found = []
    for part in spec.split(","):
        key, _, val = part.partition("=")
        key = key.strip().lower()
        if key in ("src", "source"):
            found.append(val)
        elif key == "volume-opt" and val.lower().startswith("device="):
            found.append(val[len("device=") :])
    return found


def volume_findings(tokens: List[str]) -> List[str]:
    """Bind mounts (``-v``/``--volume``/``--mount``) whose host side is root-equivalent."""
    found = []
    for tok, nxt in zip(tokens[1:], tokens[2:] + [None]):
        spec = _volume_spec(tok, nxt)
        if spec and ":" in spec[1] and _forbidden_host(spec[1].split(":", 1)[0]):
            found.append(f"{spec[0]}{spec[1]}")
        mount = _flag_value(tok, nxt, "--mount")
        if mount is not None and any(_forbidden_host(src) for src in _mount_sources(mount)):
            found.append(f"--mount {mount}")
    return found
