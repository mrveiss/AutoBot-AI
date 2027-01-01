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
_JWK = re.compile(rb"(?P<brace>[{}]+)|" + _JWK_KIND + rb'|"(?:(?P<d>d|priv)|(?P<k>k))\\*"\s*:\s*\\*"[A-Za-z0-9_-]{20}')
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
    seen: set[str | None] = set()
    for part in _JWK.finditer(text):
        if part.lastgroup == "brace":
            seen.clear()
            continue
        seen.add(part.lastgroup)
        if seen >= {"pair", "d"} or seen >= {"shared", "k"}:
            return True
    return False


def is_key_material(head: bytes) -> bool:
    """Whether *head*, the start of a file or all of it, is or holds a private key or a keystore."""
    if head.startswith(_KEYSTORES) or _DER.match(head) or _PGP_PACKET.match(head):
        return True
    return bool(_OTHER_TEXT.match(head) or _ARMOUR.search(head)) or _holds_private_jwk(head)


def _strings_in(value: object) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for part in value.values():
            yield from _strings_in(part)
    elif isinstance(value, (list, tuple)):
        yield "\n".join(part for part in value if isinstance(part, str))  # a key may be kept line by line
        for part in value:
            yield from _strings_in(part)


def value_holds_key(value: object) -> bool:
    """Whether a string in *value* is a private key, or an object in it is a JSON Web Key."""
    texts = [*_strings_in(value), json.dumps(value, default=str)]
    # The last line: a value is whole, so an armour with nothing after it is a mention, not a key that was cut off.
    return any(is_key_material(f"{text}\n-".encode("utf-8", errors="replace")) for text in texts)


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
