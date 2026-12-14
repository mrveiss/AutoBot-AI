#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Install bun globally from npm at the version package.json's `packageManager` pins (#22907). That field is the one
# place the bun version is declared: the Dockerfile and the CI workflows all install bun through this script.
# Extra arguments are further npm packages to install alongside (e.g. the dxt CLI).
#
# POSIX sh on purpose: the Dockerfile's node:lts-alpine stage has no bash.

set -eu

TOOL_DIR="$(cd "$(dirname "$0")/.." && pwd)"
spec="$(node -p "require(process.argv[1]).packageManager || ''" "$TOOL_DIR/package.json")"
case "$spec" in
    bun@[0-9]*.[0-9]*.[0-9]*) ;;
    *)
        echo "install-bun: package.json packageManager must pin bun@x.y.z, got '$spec'" >&2
        exit 1
        ;;
esac
npm install --global "$spec" "$@"
