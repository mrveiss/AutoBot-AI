# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A renewed certificate is one a client can verify, or the renewal is refused (#23965)."""

import ast
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from services.certificate_renewal import CertificateNotRenewable, renewed_certificate

_BACKEND = Path(__file__).resolve().parents[2]


def _openssl(*args) -> str:
    return subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True, encoding="utf-8").stdout


def _self_signed(folder: Path, subject: str, *names: str) -> Path:
    key, cert = folder / "key.pem", folder / "cert.pem"
    names = ("-addext", f"subjectAltName={','.join(names)}") if names else ()
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", subject, *names, "-keyout", key, "-out", cert)
    return cert


def _renewed(folder: Path, old: Path) -> tuple[Path, Path]:
    cert, key = folder / "new-cert.pem", folder / "new-key.pem"
    for path, text in zip((cert, key), renewed_certificate(old.read_text(encoding="utf-8"))):
        path.write_text(text, encoding="utf-8")
    return cert, key


def test_it_verifies_by_every_name_the_old_one_had(tmp_path) -> None:
    old = _self_signed(tmp_path, "/O=AutoBot/CN=node1", "DNS:node1", "DNS:node1.lan", "IP:192.0.2.8")
    cert, key = _renewed(tmp_path, old)
    for check in (("-verify_hostname", "node1"), ("-verify_hostname", "node1.lan"), ("-verify_ip", "192.0.2.8")):
        _openssl("verify", *check, "-CAfile", cert, cert)
    assert _openssl("x509", "-in", cert, "-noout", "-subject") == _openssl("x509", "-in", old, "-noout", "-subject")
    public = _openssl("x509", "-in", cert, "-noout", "-pubkey")
    assert public == _openssl("pkey", "-in", key, "-pubout")
    assert public != _openssl("x509", "-in", old, "-noout", "-pubkey"), "the key is new"


@pytest.mark.parametrize(("name", "check"), [("node1", "-verify_hostname"), ("192.0.2.8", "-verify_ip")])
def test_without_names_it_gets_its_common_name(tmp_path, name, check) -> None:
    cert, _ = _renewed(tmp_path, _self_signed(tmp_path, f"/CN={name}"))
    _openssl("verify", check, name, "-CAfile", cert, cert)


def test_one_that_an_authority_signed_is_refused_with_the_reason(tmp_path) -> None:
    authority = _self_signed(tmp_path, "/CN=Company Root")
    request, signed = tmp_path / "request.pem", tmp_path / "signed.pem"
    own_key = ("-newkey", "rsa:2048", "-nodes", "-keyout", tmp_path / "node-key.pem")
    _openssl("req", "-new", *own_key, "-subj", "/CN=node1", "-out", request)
    issue = ("x509", "-req", "-in", request, "-CA", authority, "-CAkey", tmp_path / "key.pem", "-set_serial", 1)
    _openssl(*issue, "-out", signed)
    with pytest.raises(CertificateNotRenewable, match="does not hold its key.*current one stays in use"):
        renewed_certificate(signed.read_text(encoding="utf-8"))


def test_one_from_the_old_renewal_is_renewed(tmp_path) -> None:
    """It names an authority that never existed and is signed with its own key."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    subject, issuer = (x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, cn)]) for cn in ("node1", "SLM-CA"))
    builder = x509.CertificateBuilder(issuer, subject, key.public_key(), x509.random_serial_number())
    broken = builder.not_valid_before(now).not_valid_after(now + timedelta(days=9)).sign(key, hashes.SHA256())
    old = tmp_path / "cert.pem"
    old.write_bytes(broken.public_bytes(serialization.Encoding.PEM))
    cert, _ = _renewed(tmp_path, old)
    _openssl("verify", "-verify_hostname", "node1", "-CAfile", cert, cert)


def test_one_that_names_no_host_is_refused(tmp_path) -> None:
    with pytest.raises(CertificateNotRenewable, match="names no host"):
        renewed_certificate(_self_signed(tmp_path, "/O=AutoBot").read_text(encoding="utf-8"))


def _functions(path: str) -> dict[str, str]:
    source = (_BACKEND / path).read_text(encoding="utf-8")
    functions = (n for n in ast.walk(ast.parse(source)) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
    return {node.name: ast.get_source_segment(source, node) or "" for node in functions}


def test_renew_rotate_and_bulk_renew_go_through_it_and_pass_the_reason_on() -> None:
    service, api = _functions("services/tls_credentials.py"), _functions("api/tls.py")
    assert "renewed_certificate(existing" in service["renew_certificate"]
    assert "ca_cert=cert_pem" in service["renew_certificate"], "stored with the authority it verifies against"
    assert "self.renew_certificate(" in service["rotate_certificate"]
    for route in ("renew_tls_certificate", "rotate_tls_certificate"):
        assert "_renewal_error(e, " in api[route]
    assert "HTTP_409_CONFLICT, detail=str(error)" in api["_renewal_error"]
    assert "str(e) if isinstance(e, CertificateNotRenewable)" in api["_renew_single_certificate"]
