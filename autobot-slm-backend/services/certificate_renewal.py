# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
"""A new certificate in place of a stored one, that clients can verify (#23965).

Only a self-signed certificate can be renewed here: it is its own authority, so a new key and a new
certificate are complete by themselves. One that a certificate authority signed needs that authority's
key, which the SLM does not hold; signing it with anything else gives a certificate nobody accepts.
"""

import ipaddress
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa

_VALID_DAYS = 365


class CertificateNotRenewable(ValueError):
    """The message is for the person who pressed the button."""


def _is_self_signed(certificate: x509.Certificate) -> bool:
    """Signed with its own key, whatever issuer it names.

    Renewing used to give a certificate the issuer "SLM-CA" and sign it with the certificate's own key.
    No such authority exists, so those are renewed here like any other self-signed one.
    """
    key = certificate.public_key()
    if not isinstance(key, rsa.RSAPublicKey):
        return _names_itself_as_issuer(certificate)
    try:
        key.verify(
            certificate.signature,
            certificate.tbs_certificate_bytes,
            certificate.signature_algorithm_parameters,
            certificate.signature_hash_algorithm,
        )
    except (TypeError, UnsupportedAlgorithm, InvalidSignature):
        return False
    return True


def _names_itself_as_issuer(certificate: x509.Certificate) -> bool:
    try:
        certificate.verify_directly_issued_by(certificate)
    except (ValueError, TypeError, InvalidSignature):
        return False
    return True


def _names(certificate: x509.Certificate) -> x509.SubjectAlternativeName:
    """The names *certificate* carries, or its common name when it carries none."""
    try:
        return certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        pass
    names = [str(name.value) for name in certificate.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)]
    if not names:
        raise CertificateNotRenewable("This certificate names no host, so a new one could not be checked.")
    try:
        return x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(names[0]))])
    except ValueError:
        return x509.SubjectAlternativeName([x509.DNSName(names[0])])


def renewed_certificate(server_cert: str) -> tuple[str, str]:
    """``(certificate, private key)`` in PEM: the subject and names of *server_cert*, a new key, a year from now.

    Raises:
        CertificateNotRenewable: a certificate authority signed *server_cert*, or it names no host.
    """
    old = x509.load_pem_x509_certificate(server_cert.encode())
    if not _is_self_signed(old):
        raise CertificateNotRenewable(
            "A certificate authority signed this certificate, and the SLM does not hold its key. "
            "Get a new certificate from that authority and add it here. The current one stays in use."
        )
    names = _names(old)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    new = (
        x509.CertificateBuilder(old.subject, old.subject, key.public_key(), x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=_VALID_DAYS))
        .add_extension(names, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
    )
    return new.public_bytes(serialization.Encoding.PEM).decode(), pem.decode()
