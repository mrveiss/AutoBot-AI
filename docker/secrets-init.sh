#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Compose secrets-init (GH#9905): auto-provision per-deployment signing secrets
# so `docker compose up` works out of the box WITHOUT any committed secret.
#
# Generates AUTOBOT_JWT_SECRET / SECRET_KEY / AUTOBOT_SECRETS_ROOT_KEY ONCE into
# the shared `autobot_secrets` volume (mounted at /secrets) and reuses them on
# every subsequent start, so all services (backend, worker, slm) share one
# stable, unique-per-deployment value. The file is written as _GEN_* keys;
# with-secrets.sh applies them only when the corresponding env var is unset, so
# an explicit operator override still wins.
#
# Secrets live only in the named volume — never in git, never printed.
set -eu

SECRETS_FILE="/secrets/autobot.env"

# Busybox-friendly 64-hex-char (32-byte) generator. No openssl dependency.
gen_hex() {
    tr -dc 'a-f0-9' </dev/urandom | head -c 64
}

# #14758: the envelope secret store's root key is not interchangeable with the
# signing secrets above. `load_root_key` base64-decodes it and REQUIRES exactly
# 32 bytes, so a 64-hex-char value decodes to 48 and is rejected. Emit url-safe
# base64 of 32 random bytes instead.
#
# #16405: this used to draw `tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32`
# first -- 32 random ALPHANUMERIC CHARACTERS (~190 bits), not 32 random bytes
# -- then base64-encoded that ASCII string into something that also happened
# to decode back to 32 bytes. `load_root_key` cannot tell the difference: both
# shapes satisfy its length check. Reading the 32 bytes straight off
# /dev/urandom, full byte range, then base64-encoding them is what the comment
# above already claimed this did.
gen_b64_32() {
    head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '\n'
}

# Append one key only when it is absent. Per-key rather than all-or-nothing: an
# existing deployment already carrying _GEN_JWT/_GEN_SECRET_KEY must be able to
# GAIN the root key without its signing secrets being regenerated, which would
# invalidate every issued session and every envelope-encrypted secret.
ensure_key() {
    key="$1"
    gen="$2"
    if [ -f "$SECRETS_FILE" ] && grep -q "^${key}=" "$SECRETS_FILE" 2>/dev/null; then
        echo "secrets-init: ${key} already present — reusing."
        return 0
    fi
    printf '%s=%s\n' "$key" "$($gen)" >>"$SECRETS_FILE"
    echo "secrets-init: ${key} generated."
}

# Never world-readable, even momentarily: write under a restrictive umask, then
# grant access by OWNERSHIP to the autobot service user (uid/gid 999, pinned in
# both the backend and slm images) rather than by a permissive mode.
umask 077
touch "$SECRETS_FILE"
ensure_key _GEN_JWT gen_hex
ensure_key _GEN_SECRET_KEY gen_hex
ensure_key _GEN_SECRETS_ROOT_KEY gen_b64_32
# #23110: the Company OS secrets master key; an existing one is reused, never regenerated.
ensure_key _GEN_LLC_SECRET_MASTER_KEY gen_b64_32
# #16375: the backend's /api/metrics/prometheus refuses a scrape without this.
ensure_key _GEN_PROMETHEUS_SCRAPE_TOKEN gen_hex
chown 999:999 "$SECRETS_FILE"
chmod 640 "$SECRETS_FILE"

# #16375: Prometheus presents the same token from its own file
# (bearer_token_file). It runs as nobody (65534), which must not read
# autobot.env, so the one value it needs is copied out, group-readable by it
# alone. Rewritten on every start so it always matches autobot.env.
TOKEN_FILE="/secrets/prometheus_scrape_token"
sed -n 's/^_GEN_PROMETHEUS_SCRAPE_TOKEN=//p' "$SECRETS_FILE" | head -n 1 | tr -d '\n' >"$TOKEN_FILE"
chown 0:65534 "$TOKEN_FILE"
chmod 640 "$TOKEN_FILE"
echo "secrets-init: done (values not printed)."
