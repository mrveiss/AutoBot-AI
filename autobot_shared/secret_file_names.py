# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""File names that hold secrets: the one list a crawler or indexer must never ingest (#19339).

A file is matched by its NAME, not its content. A stem naming a credential (``credentials.json``,
``api-token.txt``, ``db_password.conf``) is judged by the shared redaction vocabulary
(``secret_redaction.is_credential_file_stem``), and a key or env file shape (``*.pem``, ``id_rsa``,
``.env.local``) by the globs below. Stem words are split on ``-``, ``_``, ``.`` and spaces, so
``tokenizer.py`` or ``secretary.md`` is not a match. A copy holds what its original held, so a name
with a copy mark (``.env~``, ``.netrc.bak``, ``#.env#``) is judged as the name it was copied from (#23641).
"""

from __future__ import annotations

import fnmatch
import re

from autobot_shared.secret_redaction import is_credential_file_stem

#: Extensions of private keys and keystores (#23641). ``.der``, like ``.pem``, holds a private key as often as a
#: certificate and the name does not tell which; ``.crt`` and ``.cer`` are certificates, not secrets.
_KEY_EXTENSIONS: tuple[str, ...] = (
    "key", "pem", "p12", "pfx", "jks", "keystore", "kdbx",
    "der", "p8", "pk8", "ppk", "pvk", "snk", "jceks", "bks", "keytab", "kdb",
)  # fmt: skip
#: File-name shapes of keys, keystores and env files, matched case-insensitively. A key extension marks the name
#: with more after it too, as ``.env`` does: ``server.pem.bak`` or ``server.pem.expired`` holds the key (#23641).
SECRET_FILE_GLOBS: tuple[str, ...] = (
    *(glob for ext in _KEY_EXTENSIONS for glob in (f"*.{ext}", f"*.{ext}.*")),
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*",
    ".env", ".env.*", "*.env", "*.env.*", ".env[-_]*", ".envrc", ".netrc", ".pgpass", ".htpasswd",
    ".npmrc", ".pypirc", "shadow", "gshadow", "shadow-", "gshadow-", "credentials*.json",
    # Client configs that hold a password or token in plain text (#23674).
    ".my.cnf", ".s3cfg", ".boto", ".dockercfg", ".terraformrc",
    # Directories whose ordinary-looking files (``.kube/config``) hold credentials: a path check tests each part.
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker",
    # Names the SLM node command check refused from its own list (#23659).
    "*.secret", "*.passwd", "*.password", "*.credentials", "*.token", "*.htpasswd", "*.netrc",
    "authorized_keys", "known_hosts",
    # The same, and private keys, behind a separator: ``my_id_rsa``, but not ``valid_rsa``.
    *(f"*[._-]{name}" for name in ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "authorized_keys", "known_hosts")),
)  # fmt: skip
#: Suffixes of plain data files, where a bare ``key`` stem is a key file rather than prose.
_KEY_DATA_SUFFIXES: frozenset[str] = frozenset({"json", "yaml", "yml", "txt", "toml", "ini", "conf", "cfg"})
#: The longest base name a file system takes, in bytes. No real number or date stamp is longer, and the bound keeps
#: a long argument of ``-1-1-1...`` from being scanned to its end once per stamp start (#23675).
_NAME_MAX = 255
#: One mark a copy adds to the end of its original's name (#23641): ``~`` or ``.~1~`` (an editor, ``cp --backup``);
#: a backup word after ``.``, ``_`` or ``-`` (``.bak``, ``_old``); a number or date stamp (``.1``, ``-2026-12-23``;
#: Ansible's ``backup: true`` adds a process id, a time and a ``~``: ``key.pem.1234.2026-12-23@10:11:12~``); a
#: compressor's suffix (``.gz``); or vim's swap suffix (``.swp``, then ``.swo`` and down while that file exists).
_COPY_MARK_RE = re.compile(
    r"(?:~|\.~\d+~|[._-](?:bak|backup|old|orig|save|tmp)|[._-]\d[^._~]{0,%d}|\.(?:gz|bz2|xz|zst)|\.sw[a-p])\Z"
    % _NAME_MAX
)
#: A run of number stamps, the first one captured. The parts of one dotted or dashed number (an OID, a long version, a
#: date and time) then count as one mark. The first stamp is the one kept, so the separator after the name before the
#: run stays: ``server.pem.1-2.enc`` still matches ``*.pem.*``. Linear: a match takes its whole run at once.
_STAMP_RUN_RE = re.compile(r"([._-]\d+)(?:[._-]\d+)+")
#: The most copy marks taken off one name: a real copy carries a few (``.netrc.bak.gz~`` has three), and the bound
#: keeps a long command argument from costing one full judgement per mark. A name with more is judged a secret.
_MAX_COPY_MARKS = 8


def is_secret_file_name(name: str, *, by_stem: bool = True) -> bool:
    """Whether the file called *name* (a base name, not a path) looks like it holds a secret.

    The name is judged, then judged again each time a copy mark is taken off (``.netrc.bak~``, ``.netrc.bak``,
    ``.netrc``), so a copy of a secret file, a backup or an editor's working file, is a secret too. A run of ``~`` is
    one mark. A name with marks still on it past the bound is judged once more with each run of number stamps as one
    mark, so the OID ``1.3.6.1.4.1.311.21.8.1`` stays ordinary; if that does not reach the end either, it is secret.

    Without *by_stem* only the shapes in :data:`SECRET_FILE_GLOBS` count, not a credential word in the stem: for a
    caller that knows the name is a source file's, where ``secrets`` names the subject.
    """
    lowered = re.sub(r"~{2,}", "~", name.lower())
    verdict = _judge_copy_marks(lowered, by_stem)
    if verdict is None:
        verdict = _judge_copy_marks(_STAMP_RUN_RE.sub(r"\1", lowered), by_stem)
    return verdict is not False


def _judge_copy_marks(lowered: str, by_stem: bool) -> bool | None:
    """Whether *lowered*, or a name it is a copy of, has a secret shape; ``None`` if the bound ran out first."""
    for _ in range(_MAX_COPY_MARKS + 1):
        if _has_secret_shape(lowered, by_stem):
            return True
        original = _without_copy_mark(lowered)
        if original in (lowered, ""):
            return False
        lowered = original
    return None


def _without_copy_mark(lowered: str) -> str:
    """*lowered* less one copy mark: the ``#`` around an Emacs auto-save, else one at its end, else a leading dot.

    The ``#`` pair goes first: a number stamp would otherwise take the closing ``#`` with it (``#.my.cnf.1#``).
    It waits when a ``#`` inside it is not a pair of its own: in ``#.netrc#.1#`` the stamp is ``.1#``.
    vim hides its swap file, so ``.id_rsa.swp`` loses ``.swp`` and then the dot; ``.env.swp`` is ``.env``'s.
    """
    paired = len(lowered) > 2 and lowered[0] == lowered[-1] == "#"
    inner = lowered[1:-1]
    if paired and ("#" not in inner or inner[0] == inner[-1] == "#"):
        return inner
    original = _COPY_MARK_RE.sub("", lowered, count=1)
    if original != lowered:
        return original
    if paired:
        return inner
    return lowered[1:] if lowered.startswith(".") else lowered


def _has_secret_shape(lowered: str, by_stem: bool) -> bool:
    """Whether the lower-cased name matches a secret file glob or, with *by_stem*, its stem names a credential."""
    if any(fnmatch.fnmatch(lowered, glob) for glob in SECRET_FILE_GLOBS):
        return True
    if not by_stem:
        return False
    stem, _dot, suffix = lowered.rpartition(".") if "." in lowered.lstrip(".") else (lowered, "", "")
    return is_credential_file_stem(stem, data_file=suffix in _KEY_DATA_SUFFIXES)
