#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Install the pinned gh into the host tool cache and put it on PATH for the later steps of the job (#22975).
# The version and the release's own sha256 per architecture are declared here and nowhere else; a bump changes this
# block only. The archive is checked against the pinned digest before anything is extracted or installed.
set -euo pipefail

readonly GH_VERSION="2.106.1"
declare -A GH_SHA256=(
  [amd64]="1bbab1a7006c882dcfb729ea48dd592958b0a681b38da26692018f941955266d"   # pragma: allowlist secret  (a release sha256, not a secret)
  [arm64]="b661012cb007e5bb27ddc95946c1a4280d266f93af0c99cae7623b7480b72024"   # pragma: allowlist secret  (a release sha256, not a secret)
)

if command -v gh >/dev/null 2>&1; then
  echo "setup-gh: gh already on PATH ($(command -v gh)); nothing to install"
  exit 0
fi

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *) echo "::error::setup-gh: no pinned gh build for $(uname -m)" >&2; exit 1 ;;
esac

# tool-dir adds the per-version host directory to PATH for later steps and reports dir and hit.
out="$(mktemp)"
trap 'rm -f "$out"' EXIT
GITHUB_OUTPUT="$out" bash "${GITHUB_WORKSPACE}/scripts/ci/host_venv_cache.sh" tool-dir gh "${GH_VERSION}"
dir="$(sed -n 's/^dir=//p' "$out")"
hit="$(sed -n 's/^hit=//p' "$out")"
[ -n "$dir" ] || { echo "::error::setup-gh: the host tool cache gave no directory" >&2; exit 1; }
if [ "$hit" = "true" ]; then
  echo "setup-gh: gh ${GH_VERSION} served from the host tool cache (0 bytes downloaded)"
  exit 0
fi

work="$(mktemp -d)"
trap 'rm -f "$out"; rm -rf "$work"' EXIT
tarball="gh_${GH_VERSION}_linux_${arch}.tar.gz"
curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 --connect-timeout 10 -o "$work/$tarball" \
  "https://github.com/cli/cli/releases/download/v${GH_VERSION}/${tarball}"  # noqa: pinned upstream release URL; the version is GH_VERSION above
echo "${GH_SHA256[$arch]}  $work/$tarball" | sha256sum --check --status \
  || { echo "::error::setup-gh: $tarball does not match its pinned sha256" >&2; exit 1; }
tar xzf "$work/$tarball" -C "$work" "gh_${GH_VERSION}_linux_${arch}/bin/gh"
install -m 0755 "$work/gh_${GH_VERSION}_linux_${arch}/bin/gh" "$dir/gh.$$"
mv -f "$dir/gh.$$" "$dir/gh"   # rename: a concurrent reader never sees a partial file
echo "setup-gh: installed gh ${GH_VERSION} (${arch}) into the host tool cache"
