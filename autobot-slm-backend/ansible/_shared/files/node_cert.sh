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
#   node_cert.sh record   on the SLM: keep a copy of the certificate a node uses, for the next step
#   node_cert.sh waiting  on the SLM: "ready", or "waiting for <names>" without one that verifies
#   node_cert.sh deploy   on the node: put a certificate and key from the SLM's TLS page in place (#23971)
#   node_cert.sh trust    on the node: put the CA certificate where its services look for it
#
# Environment: NODE_CERT_DIR (node), NODE_CERT_SAN (the names it must carry), NODE_CERT_CA (the CA
# certificate, PEM), NODE_CERT_CN (request, sign), NODE_CERT_CSR and NODE_CERT_CA_DIR (sign), NODE_CERT_NEW (install, record: PEM;
# empty in record for a node without a certificate), NODE_CERT_ROWS (record, waiting: inventory names).
# deploy reads cert.pem and key.pem in NODE_CERT_NEW_DIR, and NODE_CERT_ADDRESS, where other nodes reach this one.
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

# Only against the given CA; a certificate file may bring its own intermediates. Without the two flags openssl also trusts the machine's own store, and a
# company or public certificate would pass for one of ours.
verifies_with() {  # $1 CA file  $2 certificate
    openssl verify -no_check_time -no-CApath -no-CAstore -CAfile "$1" -untrusted "$2" "$2" >/dev/null 2>&1
}

# The same, at this moment: neither the certificate nor what signed it has expired.
valid_now() {  # $1 CA file  $2 certificate
    openssl verify -no-CApath -no-CAstore -CAfile "$1" -untrusted "$2" "$2" >/dev/null 2>&1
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

trusts_another_ca() {
    [[ -f "${NODE_CERT_DIR}/ca-cert.pem" ]] &&
        [[ "$(openssl x509 -in "${NODE_CERT_DIR}/ca-cert.pem" -noout -pubkey)" != \
            "$(openssl x509 -noout -pubkey <<<"$NODE_CERT_CA")" ]]
}

state() {
    node_files || { echo "skip no certificate and key on this node"; return; }
    if trusts_another_ca; then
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
    openssl x509 -in "${NODE_CERT_CA_DIR}/ca-cert.pem" -noout -checkend 0 >/dev/null || die "the fleet CA has expired"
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
keep_a_copy() {  # $1 certificate
    for backup in "$1".[0-9]*; do
        if cmp -s "$backup" "$1"; then return; fi
    done
    backup="$(mktemp "$1.$(date -u +%Y%m%dT%H%M%SZ).XXXX")"
    cp -p "$1" "$backup"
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
    keep_a_copy "$CERT"
    mv -f "$new" "$CERT"
    if ! reload_nginx; then
        cp -p "$backup" "$new"
        mv -f "$new" "$CERT"
        reload_nginx || die "nginx did not take the new certificate, nor the old one that is back in place"
        die "nginx did not take the new certificate; the old one is back in place"
    fi
    echo "replaced; the old certificate is kept as ${backup##*/}"
}

# Where there is a fleet CA the nodes check each other, or will after their next update.
verified_by_others() {  # $1 new certificate
    local ca="${NODE_CERT_DIR}/ca-cert.pem" advice="" address
    address="$(san_entry "$NODE_CERT_ADDRESS")"
    if [[ -n "$NODE_CERT_CA" ]] && ! trusts_another_ca; then
        if [[ ! -f "$CERT" ]] || from_ca "$CERT" || is_own_self_signed "$CERT"; then
            advice=" An update gives this node one that is."
        else
            advice=" To use one from your own CA, put that CA's certificate at ${ca} on this node first."
        fi
        from_ca "$1" || die "it is not from the fleet CA, so other nodes would refuse this one.${advice}"
    elif [[ -f "$ca" ]]; then
        verifies_with "$ca" "$1" || die "it is not from the CA that this node trusts"
    elif [[ ! -f "$CERT" || -n "$(NODE_CERT_SAN="$address" missing_name "$CERT")" ]]; then
        return 0  # nobody checks, and the one in use does not name the address either
    fi
    [[ -z "$(NODE_CERT_SAN="$address" missing_name "$1")" ]] ||
        die "it is not valid for the address other nodes use for this one"
}

# Gives a new file the owner and mode of the one in use and keeps a copy of that; sets $backup, or empties it.
ready_to_replace() {  # $1 in use  $2 new
    backup=""
    [[ -f "$1" ]] || return 0
    chown --reference="$1" "$2"
    chmod --reference="$1" "$2"
    keep_a_copy "$1"
}

put_back() {  # $1 in use  $2 copy, or nothing when there was no file
    if [[ -z "$2" ]]; then rm -f "$1"; return; fi
    cp -p "$2" "$new/old" && mv -f "$new/old" "$1"
}

# After any step that failed: a new key beside the old certificate would stop every service that reads them.
undo_deploy() {  # $1 why  $2 copy of the key  $3 copy of the certificate
    local back=yes
    put_back "$KEY" "$2" || back=""
    put_back "$CERT" "$3" || back=""
    [[ -n "$back" ]] || die "$1, and what was there before could not be put back"
    reload_nginx || die "$1, and it does not accept what was there before either"
    die "$1; the old one is back in place"
}

deploy() {
    local cert="${NODE_CERT_NEW_DIR}/cert.pem" key="${NODE_CERT_NEW_DIR}/key.pem" public old_cert old_key
    mkdir -p "$NODE_CERT_DIR"
    CERT="$(readlink -f "${NODE_CERT_DIR}/server-cert.pem")"
    KEY="$(readlink -f "${NODE_CERT_DIR}/server-key.pem")"
    public="$(openssl x509 -in "$cert" -noout -pubkey 2>/dev/null)" || die "the certificate cannot be read"
    [[ "$public" == "$(openssl pkey -in "$key" -pubout 2>/dev/null)" ]] ||
        die "the certificate and the key do not belong together"
    openssl x509 -in "$cert" -noout -checkend 0 >/dev/null || die "it has expired"
    verified_by_others "$cert"
    if systemctl is-active --quiet nginx 2>/dev/null; then
        nginx -t >&2 || die "nginx does not accept its configuration as it is now"
    fi
    new="$(mktemp -d "${NODE_CERT_DIR}/new.XXXXXX")"  # beside the files in use, so that a move replaces them at once
    trap 'rm -rf "$new"' EXIT  # its own temporary folder
    install -m 644 "$cert" "$new/cert"
    install -m 600 "$key" "$new/key"
    ready_to_replace "$KEY" "$new/key"; old_key="$backup"
    ready_to_replace "$CERT" "$new/cert"; old_cert="$backup"
    if ! { mv -f "$new/key" "$KEY" && mv -f "$new/cert" "$CERT"; }; then
        undo_deploy "the new certificate and key could not be put in place" "$old_key" "$old_cert"
    fi
    reload_nginx || undo_deploy "nginx did not take the new certificate" "$old_key" "$old_cert"
    echo "deployed"
}

# Prints the entries of NODE_CERT_ROWS, one per line: a node's name, URL-encoded because it becomes a file
# name, and for `waiting` "=" and the address other nodes reach it by.
rows() {
    local entry='[A-Za-z0-9._~%-]+(=[A-Za-z0-9._:-]+)?'
    [[ "$NODE_CERT_ROWS" =~ ^${entry}(,${entry})*$ ]] || die "unusable node names"
    printf '%s\n' ${NODE_CERT_ROWS//,/ }
}

record() {
    local names name
    names="$(rows)" || die "${names#failed: }"
    mkdir -p "${NODE_CERT_CA_DIR}/nodes"
    for name in $names; do
        printf '%s\n' "${NODE_CERT_NEW:-none}" >"${NODE_CERT_CA_DIR}/nodes/${name}.pem"
    done
}

# A node whose services have the CA refuses every other node without a certificate from it. So the CA goes
# to none of them while one is missing, an offline or a new node included.
not_ready() {  # $1 record  $2 address or nothing; prints why the others would refuse the node
    [[ -f "$1" ]] || { echo "not updated yet"; return; }
    [[ "$(cat "$1")" != none ]] || return 0
    from_ca "$1" || { echo "its certificate is not from the fleet CA"; return; }
    openssl x509 -in "$1" -noout -checkend 0 >/dev/null || { echo "its certificate has expired"; return; }
    valid_now "${NODE_CERT_CA_DIR}/ca-cert.pem" "$1" || { echo "its certificate is not valid at this time"; return; }
    [[ -z "$2" ]] || [[ -z "$(NODE_CERT_SAN="$(san_entry "$2")" missing_name "$1")" ]] ||
        echo "its certificate does not carry $2"
}

san_entry() {  # $1 address or host name
    if [[ "$1" == *:* || "$1" =~ ^[0-9.]+$ ]]; then echo "IP:$1"; else echo "DNS:$1"; fi
}

waiting() {
    local entries entry why missing=""
    entries="$(rows)" || die "${entries#failed: }"
    NODE_CERT_CA="$(cat "${NODE_CERT_CA_DIR}/ca-cert.pem")"
    if ! valid_now "${NODE_CERT_CA_DIR}/ca-cert.pem" "${NODE_CERT_CA_DIR}/ca-cert.pem"; then
        echo "waiting for a fleet CA that is valid at this time"
        return
    fi
    for entry in $entries; do
        why="$(not_ready "${NODE_CERT_CA_DIR}/nodes/${entry%%=*}.pem" "$([[ "$entry" != *=* ]] || echo "${entry#*=}")")"
        [[ -z "$why" ]] || missing+="${missing:+, }${entry%%=*} (${why})"
    done
    if [[ -n "$missing" ]]; then echo "waiting for ${missing}"; else echo "ready"; fi
}

trust() {
    local ca="${NODE_CERT_DIR}/ca-cert.pem" new
    if trusts_another_ca; then echo "skip this node trusts another CA"; return; fi
    if node_files && ! from_ca "$CERT"; then echo "skip this node's own certificate is not from the fleet CA"; return; fi
    if [[ -f "$ca" && "$(cat "$ca")" == "$(printf '%s' "$NODE_CERT_CA")" ]]; then echo "trusted already"; return; fi
    mkdir -p "$NODE_CERT_DIR"
    [[ ! -f "$ca" ]] || keep_a_copy "$ca"
    new="$(mktemp "${ca}.new.XXXXXX")"
    printf '%s\n' "$(printf '%s' "$NODE_CERT_CA")" >"$new"
    chmod 644 "$new"
    mv -f "$new" "$ca"
    echo "trusted now"
}

case "${1:-}" in
    state) state ;;
    request) request ;;
    sign) sign ;;
    install) install_new ;;
    record) record ;;
    waiting) waiting ;;
    trust) trust ;;
    deploy) deploy ;;
    *) die "usage: node_cert.sh state|request|sign|install|record|waiting|trust|deploy" ;;
esac
