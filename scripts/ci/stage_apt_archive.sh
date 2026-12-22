#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Stage what apt downloaded (the .debs and the partial downloads it resumes from) into a directory the
# apt archive cache saves (#18102, #23497). ci.yml's provision-packages job and cache-warm.yml both call it.
# Usage: stage_apt_archive.sh <destination>
set -euo pipefail
dst="${1:?usage: stage_apt_archive.sh <destination>}"
rm -rf "$dst" && mkdir -p "$dst/partial"
sudo cp /var/cache/apt/archives/*.deb "$dst"/ 2>/dev/null || true
sudo cp /var/cache/apt/archives/partial/* "$dst/partial"/ 2>/dev/null || true
sudo chown -R "$(id -u):$(id -g)" "$dst"
echo "staged $(find "$dst" -maxdepth 1 -name '*.deb' | wc -l) .deb(s), $(du -sb "$dst" | cut -f1) bytes"
