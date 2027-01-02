# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""Whether a file holds a private key, judged by its content (#23684, #24146).

The names of ``autobot_shared/secret_file_names.py`` cannot tell that ``backup.dat`` is a key.
:func:`is_key_material` judges what it is given; :func:`holds_key_material` reads the start of a file, so it does
not see a key that begins after :data:`HEAD_BYTES`. Not seen by either: a key in an archive or a compressed file,
one in UTF-16 text, and a bare secret without a format of its own, such as a password.
:func:`value_holds_key` asks the same of a value made of strings, lists and mappings, such as the metadata of a text.
"""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Iterator, Mapping
from itertools import groupby

#: How much of a file is read. A certificate chain in front of the key fits; a listing reads this once per file.
HEAD_BYTES = 32 * 1024

_BREAK = rb"(?:[ \t\r\n]|\\+[rn])"
_BASE64 = rb"(?:[A-Za-z0-9+/]|\\+/)"  # JSON may write the slash as ``\/``
#: The two armour lines of a private key, shared by the file check below and by anything that reads a stream.
_BEGIN_LINE = r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----"
_END_LINE = r"-----END (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----"
#: PEM, OpenSSH and PGP armour, anywhere in the text: a chain or a comment can come first, and a JSON or YAML file
#: can hold the key as a value. The line break may be written as ``\n``. What follows has to look like a key or its
#: headers, so a program or a document that only names the armour is not a key.
_ARMOUR = re.compile(
    _BEGIN_LINE.encode("ascii")
    + _BREAK
    + rb"*(?:"
    + _BASE64
    + rb"{16}|[A-Za-z][A-Za-z-]{2,30}: |"
    + _BASE64
    + rb"{0,15}\Z)"
)
#: The two text formats without that armour: PuTTY's, and the one of commercial SSH.
_OTHER_TEXT = re.compile(rb"\s*(?:PuTTY-User-Key-File-\d|---- BEGIN SSH2 ENCRYPTED PRIVATE[ ]KEY ----)")

#: An ASN.1 sequence with its length, then what only these begin with: the version of a PKCS#12 file (3, and the
#: sequence with the contents), the version of a private key (0 or 1), or the name of a password-based cipher, for
#: an encrypted key. A certificate, a signing request and a public key start with another sequence.
_SEQUENCE = rb"\x30(?:[\x00-\x80]|\x81.|\x82..|\x83.{3}|\x84.{4})"
_DER = re.compile(
    _SEQUENCE + rb"(?:\x02\x01\x03\x30|\x02\x01\x00[\x02\x30]|\x02\x01\x01[\x04\x30]|"
    # pkcs-5 (1.2.840.113549.1.5) and the ciphers of pkcs-12 (1.2.840.113549.1.12.1)
    + _SEQUENCE + rb"\x06.\x2a\x86\x48\x86\xf7\x0d\x01(?:\x05|\x0c\x01))",
    re.DOTALL,
)
#: A secret-key packet of PGP: its tag in the old or the new form, its length, the version and the date, and for
#: the old versions the days it is valid; then a known algorithm.
_PGP_PACKET = re.compile(
    rb"(?:\x94.|\x95..|\x96.{4}|\xc5(?:[\x00-\xbf]|[\xc0-\xdf].|\xff.{4}))"
    rb"(?:[\x04-\x06].{4}|[\x02\x03].{6})[\x01-\x03\x10-\x13\x16\x19-\x1c]",
    re.DOTALL,
)
#: A JSON Web Key names its kind, and the member that makes it private: ``d``, ``priv`` or, for a shared key, ``k``.
#: The quotes may be escaped, as in a key that is itself a JSON string.
_JWK_KIND = rb'"kty\\*"\s*:\s*\\*"(?:(?P<pair>RSA|EC|OKP|AKP)|(?P<shared>oct))\\*"'
_JWK = re.compile(
    _JWK_KIND
    + rb'|"(?:(?P<d>d|priv)|(?P<k>k))\\*"\s*:\s*\\*"[A-Za-z0-9_-]{20}[^"\\\r\n]*(?:\\*")?'
    # A string, skipped whole so that what it says opens no object. It is one only where JSON can end it.
    + rb'|(?<!\\)"(?![^"\r\n]*\{\s*\\)(?:[^"\\\r\n]|\\.)*"(?=\s*(?:[:,}\]]|$))'
    + rb"|(?P<open>\{)|(?P<close>\}(?:\"(?=\s*[,}\]]))?)"
)
_JWK_PRIVATE = re.compile(r"[A-Za-z0-9_-]{20}")
#: A line inside an armoured key that is kept line by line: base64, a header, or nothing.
_KEY_LINE = re.compile(r"[A-Za-z0-9+/=\\]*|[A-Za-z][A-Za-z-]{2,30}: .*")
_BEGINS_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ ){0,3}PRIVATE KEY(?: BLOCK)?-----\Z")
#: The least base64, over its lines, that makes the lines after a header a key's body, and the shortest line that
#: counts towards it.
_BODY_CHARS = 32
_BODY_LINE_CHARS = 16
#: Java's two keystores and KeePass.
_KEYSTORES = (b"\xfe\xed\xfe\xed\x00\x00\x00", b"\xce\xce\xce\xce\x00\x00\x00", b"\x03\xd9\xa2\x9a")


def armour_markers() -> tuple[re.Pattern[str], re.Pattern[str]]:
    """The patterns of a private key's BEGIN and END lines, for text."""
    return re.compile(_BEGIN_LINE), re.compile(_END_LINE)


def ends_inside_key(text: str) -> bool:
    """True when the last private key block begun in ``text`` was not ended."""
    begin, end = armour_markers()
    begins = [match.start() for match in begin.finditer(text)]
    ends = [match.start() for match in end.finditer(text)]
    return bool(begins) and (not ends or begins[-1] > ends[-1])


def _holds_private_jwk(text: bytes) -> bool:
    """Whether one object names its kind and holds the private member; the parts of two objects do not make a key."""
    if not re.search(_JWK_KIND, text):
        return False
    if (verdict := _judged_as_json(text)) is not None:
        return verdict
    objects: list[set[str]] = [set()]  # the members seen of each object that is open
    for part in _JWK.finditer(text):
        if part.lastgroup == "open":
            objects.append(set())
        elif part.lastgroup == "close":
            objects.pop()
            objects = objects or [set()]
        elif part.lastgroup:
            seen = objects[-1]
            seen.add(part.lastgroup)
            if seen >= {"pair", "d"} or seen >= {"shared", "k"}:
                return True
    return False


def _judged_as_json(text: bytes) -> bool | None:
    """:func:`value_holds_key` of *text* when all of it is one JSON object or list, else None."""
    document = text.decode("utf-8", errors="replace").lstrip("\ufeff \t\r\n")
    try:
        parsed, end = json.JSONDecoder().raw_decode(document)
        if isinstance(parsed, (dict, list)) and document[end:].strip() in ("", "-"):  # "-": see value_holds_key
            return value_holds_key(parsed)
    except (ValueError, RecursionError):
        return None
    return None


def is_key_material(head: bytes) -> bool:
    """Whether *head*, the start of a file or all of it, is or holds a private key or a keystore."""
    if head.startswith(_KEYSTORES) or _DER.match(head) or _PGP_PACKET.match(head):
        return True
    return bool(_OTHER_TEXT.match(head) or _ARMOUR.search(head)) or _holds_private_jwk(head)


def _is_private_jwk(members: Mapping) -> bool:
    """Whether *members*, one object's own, are those of a private or shared JSON Web Key."""
    kind = members.get("kty")
    names = ("k",) if kind == "oct" else ("d", "priv") if kind in ("RSA", "EC", "OKP", "AKP") else ()
    return any(isinstance(value := members.get(name), str) and _JWK_PRIVATE.match(value) for name in names)


def _is_body_line(line: str) -> bool:
    """Whether *line* reads as base64 of a key and not as a word: long, and not all lower or title case."""
    return (
        len(line) >= _BODY_LINE_CHARS
        and " " not in line
        and not (line.isalpha() and (line.islower() or line.istitle()))
    )


def _key_blocks(parts: list[str]) -> Iterator[str]:
    """The armoured keys that *parts* hold as one text, one line after the other."""
    lines = [line.strip() for part in parts for line in part.splitlines() or [""]]
    for start, line in enumerate(lines):
        if not _BEGINS_KEY.search(line):
            continue
        body = []
        for following in lines[start + 1 :]:
            if not _KEY_LINE.fullmatch(following):
                break
            body.append(following)
        if sum(len(one) for one in body if _is_body_line(one)) >= _BODY_CHARS:
            yield "\n".join([line, *body])


def _text_runs(parts: list | tuple) -> Iterator[list[str]]:
    """The parts of a list that are texts, each run of neighbours by itself."""
    return (list(run) for is_text, run in groupby(parts, key=lambda part: isinstance(part, str)) if is_text)


def _lines_hold_jwk(lines: list[str]) -> bool:
    """Whether *lines* are an object kept line by line, with whatever stands around it, that is a private key.

    Only that is asked of the joined text: an armour is judged by :func:`_key_blocks`.
    """
    return any("{" in line for line in lines) and _holds_private_jwk("\n".join(lines).encode("utf-8", errors="replace"))


def value_holds_key(value: object) -> bool:
    """Whether a string in *value* is a private key, or an object in it is a JSON Web Key; at any depth."""
    pending, seen = [value], set()
    while pending:
        item = pending.pop()
        if isinstance(item, (Mapping, list, tuple, set, frozenset)):
            if id(item) in seen:
                continue
            seen.add(id(item))
        if isinstance(item, Mapping):
            if _is_private_jwk(item):
                return True
            pending.extend(part for pair in item.items() for part in pair)
        elif isinstance(item, (list, tuple, set, frozenset)):
            if isinstance(item, (list, tuple)):
                for lines in _text_runs(item):
                    if _lines_hold_jwk(lines):
                        return True
                    pending.extend(_key_blocks(lines))
            pending.extend(item)
        elif item is not None and not isinstance(item, (bool, int, float)):
            # A value is whole, so an armour with nothing after it is a mention, not a cut off key: hence the "-".
            if is_key_material(f"{item}\n-".encode("utf-8", errors="replace")):
                return True
    return False


def holds_key_material(path: str | os.PathLike[str]) -> bool:
    """Whether the regular file at *path*, a resolved path, holds a private key.

    A file that cannot be read counts as one, and so does a link: resolving leaves only a loop as a link. A
    directory, a device or a pipe has no content to judge and is never opened. Nor is there a verdict on a file
    that is gone: whoever asked finds that out by opening it.
    """
    try:
        mode = os.lstat(path).st_mode
        if not stat.S_ISREG(mode):
            return stat.S_ISLNK(mode)
        # Not blocking and no link, in case a pipe or a link has taken its place since.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return False
            head = handle.read(HEAD_BYTES)
            return head is None or is_key_material(head)  # None: it would have had to wait for the content
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
