#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# #23858: give a node a certificate from the fleet CA for the private key it already has.
#
#   node_cert.sh state    on the node: "replace <why>", "keep" or "skip <why>"
#   node_cert.sh request  on the node: a signing request made with the node's own key
#   node_cert.sh sign     on the SLM: the certificate for that request
#   node_cert.sh install  on the node: check it, copy the old one aside, put it in place, reload nginx
#
# Environment: NODE_CERT_DIR (node), NODE_CERT_SAN (the names it must carry), NODE_CERT_CA (the CA
# certificate, PEM), NODE_CERT_CN (request, sign), NODE_CERT_CSR and NODE_CERT_CA_DIR (sign), NODE_CERT_NEW (install, PEM).
#
# The answer, and "failed: <why>" on an error, are lines on stdout: Ansible runs a script on a terminal,
# where stderr is mixed into stdout and lines end in CRLF.
#
# The key is never written, moved or sent. The old certificate is only ever copied: a new one that
# cannot be used is taken back out and the command fails, so the caller can say so.
set -euo pipefail

RENEW_BEFORE=$((30 * 86400))
VALID_DAYS=365

die() { echo "failed: $*"; exit 1; }

node_files() {
    [[ -f "${NODE_CERT_DIR}/server-cert.pem" && -f "${NODE_CERT_DIR}/server-key.pem" ]] || return 1
    CERT="$(readlink -f "${NODE_CERT_DIR}/server-cert.pem")"
    KEY="$(readlink -f "${NODE_CERT_DIR}/server-key.pem")"
}

# Only against the given CA. Without the two flags openssl also trusts the machine's own store, and a
# company or public certificate would pass for one of ours.
verifies_with() {  # $1 CA file  $2 certificate
    openssl verify -no_check_time -no-CApath -no-CAstore -CAfile "$1" "$2" >/dev/null 2>&1
}

from_ca() {  # $1 certificate
    verifies_with <(printf '%s\n' "$NODE_CERT_CA") "$1"
}

fits_key() {  # $1 certificate
    [[ "$(openssl x509 -in "$1" -noout -pubkey)" == "$(openssl pkey -in "$KEY" -pubout)" ]]
}

missing_name() {  # $1 certificate; prints the first name it does not carry
    local name answer
    for name in ${NODE_CERT_SAN//,/ }; do
        case "$name" in
            IP:*) answer="$(openssl x509 -in "$1" -noout -checkip "${name#IP:}")" ;;
            *) answer="$(openssl x509 -in "$1" -noout -checkhost "${name#DNS:}")" ;;
        esac
        [[ "$answer" == *"does match"* ]] || { echo "$name"; return; }
    done
}

# Made by AutoBot itself: its own issuer, signed with its own key, and AutoBot as the organisation.
is_own_self_signed() {  # $1 certificate
    local subject issuer
    subject="$(openssl x509 -in "$1" -noout -subject -nameopt RFC2253)"
    issuer="$(openssl x509 -in "$1" -noout -issuer -nameopt RFC2253)"
    [[ "${subject#subject=}" == "${issuer#issuer=}" && ",${subject#subject=}," == *",O=AutoBot,"* ]] &&
        verifies_with "$1" "$1"
}

state() {
    node_files || { echo "skip no certificate and key on this node"; return; }
    if [[ -f "${NODE_CERT_DIR}/ca-cert.pem" ]] &&
        [[ "$(openssl x509 -in "${NODE_CERT_DIR}/ca-cert.pem" -noout -pubkey)" != \
            "$(openssl x509 -noout -pubkey <<<"$NODE_CERT_CA")" ]]; then
        echo "skip this node trusts another CA"
    elif from_ca "$CERT"; then
        if ! openssl x509 -in "$CERT" -noout -checkend "$RENEW_BEFORE" >/dev/null; then
            echo "replace it expires within 30 days"
        elif [[ -n "$(missing_name "$CERT")" ]]; then
            echo "replace it does not carry $(missing_name "$CERT")"
        else
            echo "keep"
        fi
    elif is_own_self_signed "$CERT"; then
        echo "replace it is signed by the node itself"
    else
        echo "skip it was made neither by AutoBot nor by this fleet's CA"
    fi
}

request() {
    node_files || die "no certificate and key on this node"
    openssl req -new -key "$KEY" -subj "/CN=${NODE_CERT_CN}/O=AutoBot/OU=Fleet"
}

# The names come from the caller and never from the request: a node does not choose who it is.
sign() {
    local asked
    asked="$(openssl req -noout -subject -nameopt RFC2253 -in <(printf '%s\n' "$NODE_CERT_CSR") 2>/dev/null)" ||
        die "unusable request"
    [[ "$asked" == "subject=OU=Fleet,O=AutoBot,CN=${NODE_CERT_CN}" ]] || die "the request is for another subject"
    [[ "$NODE_CERT_SAN" =~ ^(DNS|IP):[A-Za-z0-9._:-]+(,(DNS|IP):[A-Za-z0-9._:-]+)*$ ]] || die "unusable names"
    openssl x509 -req -sha256 -days "$VALID_DAYS" -set_serial "0x$(openssl rand -hex 16)" \
        -in <(printf '%s\n' "$NODE_CERT_CSR") \
        -CA "${NODE_CERT_CA_DIR}/ca-cert.pem" -CAkey "${NODE_CERT_CA_DIR}/ca-key.pem" \
        -extfile <(printf '%s\n' "subjectAltName=${NODE_CERT_SAN}" "basicConstraints=critical,CA:FALSE" \
            "keyUsage=critical,digitalSignature,keyEncipherment" "extendedKeyUsage=serverAuth,clientAuth") \
        2>/dev/null || die "the fleet CA could not sign the request"
}

# Returns non-zero when nginx runs here and cannot use the certificate that is in place.
reload_nginx() {
    systemctl is-active --quiet nginx 2>/dev/null || return 0
    nginx -t >&2 && systemctl reload nginx >&2
}

# One copy per certificate: an update that fails every time does not leave one each time.
keep_a_copy() {
    for backup in "$CERT".[0-9]*; do
        if cmp -s "$backup" "$CERT"; then return; fi
    done
    backup="$(mktemp "${CERT}.$(date -u +%Y%m%dT%H%M%SZ).XXXX")"
    cp -p "$CERT" "$backup"
}

install_new() {
    node_files || die "no certificate and key on this node"
    if systemctl is-active --quiet nginx 2>/dev/null; then
        nginx -t >&2 || die "nginx does not accept its configuration as it is now"
    fi
    new="$(mktemp "${CERT}.new.XXXXXX")"
    trap 'rm -f "$new"' EXIT  # its own temporary file, gone once it is in place
    printf '%s\n' "$NODE_CERT_NEW" >"$new"
    from_ca "$new" || die "the new certificate does not verify against the fleet CA"
    fits_key "$new" || die "the new certificate is not for this node's key"
    [[ -z "$(missing_name "$new")" ]] || die "the new certificate does not carry $(missing_name "$new")"
    chown --reference="$CERT" "$new"
    chmod --reference="$CERT" "$new"
    keep_a_copy
    mv -f "$new" "$CERT"
    if ! reload_nginx; then
        cp -p "$backup" "$new"
        mv -f "$new" "$CERT"
        reload_nginx || die "nginx did not take the new certificate, nor the old one that is back in place"
        die "nginx did not take the new certificate; the old one is back in place"
    fi
    echo "replaced; the old certificate is kept as ${backup##*/}"
}

case "${1:-}" in
    state) state ;;
    request) request ;;
    sign) sign ;;
    install) install_new ;;
    *) die "usage: node_cert.sh state|request|sign|install" ;;
esac
