#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Print the version of a tool from the one home of tool versions (#19329).
# Usage: tool-image-version.sh grafana/grafana
set -euo pipefail

images="$(dirname "${BASH_SOURCE[0]}")/../../../../autobot-slm-backend/ansible/roles/_shared/files/tool-images.yml"
version=""
if [[ -f "$images" ]]; then
    version="$(awk -v image="$1:" '$1 == "image:" && index($2, image) == 1 { print substr($2, length(image) + 1) }' "$images")"
fi
if [[ -z "$version" ]]; then
    echo "FATAL: no version of $1 in $images" >&2
    exit 1
fi
echo "$version"
