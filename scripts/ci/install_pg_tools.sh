#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Put the PostgreSQL server and client binaries (initdb, pg_ctl, postgres, psql, createdb) on PATH for a self-hosted
# runner (#22910). GitHub-hosted images ship them; the self-hosted host does not, and
# repo_tests/sync_to_slm_db_update_classify_14459_test.py runs a real scratch cluster, so without them its live-psql
# tests skip and the evidence gate refuses the run.
#
# No apt install, no root, no dpkg lock (six concurrent jobs would queue on it, #22912): the .debs the host's apt
# index resolves for the missing closure are downloaded once and unpacked with dpkg-deb into the per-version host
# tool directory (host_venv_cache.sh tool-dir), where every later job on the host finds them with 0 bytes downloaded.
# PostgreSQL locates its share and lib directories relative to the binary, so the unpacked tree is relocatable.
# The shared libraries that tree brings (libpq5 and whatever the host lacks) join LD_LIBRARY_PATH for the job.
#
# Usage: install_pg_tools.sh   (GITHUB_PATH, GITHUB_ENV and CI_HOST_CACHE_ROOT as host_venv_cache.sh reads them)
set -euo pipefail

readonly BINARIES=(initdb pg_ctl postgres psql createdb)
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"

have_all() {
  local bin
  for bin in "${BINARIES[@]}"; do
    command -v "$bin" >/dev/null 2>&1 || compgen -G "/usr/lib/postgresql/*/bin/$bin" >/dev/null || return 1
  done
}
if have_all; then
  echo "install_pg_tools: PostgreSQL binaries already on this host; nothing to install"
  exit 0
fi

# The newest server major the host's apt index offers, from the `postgresql` metapackage's own dependency.
major="$(apt-cache depends postgresql 2>/dev/null | sed -nE 's/^[[:space:]]*Depends:[[:space:]]*postgresql-([0-9]+)$/\1/p' | head -n1)"
[ -n "$major" ] || { echo "::error title=no PostgreSQL in the host apt index::apt-cache depends postgresql named no postgresql-N package" >&2; exit 1; }
codename="$(. /etc/os-release && printf '%s' "${VERSION_CODENAME:-unknown}")"

out="$(mktemp)"
work="$(mktemp -d)"
trap 'rm -f "$out"; rm -rf "$work"' EXIT
GITHUB_OUTPUT="$out" bash "$here/host_venv_cache.sh" tool-dir psql "${major}-${codename}"
dir="$(sed -n 's/^dir=//p' "$out")"
hit="$(sed -n 's/^hit=//p' "$out")"
[ -n "$dir" ] || { echo "::error::install_pg_tools: the host tool cache gave no directory" >&2; exit 1; }

root="$dir/root"
if [ "$hit" != "true" ]; then
  # `apt-get -s install` is the unprivileged dry run: its `Inst` lines are the packages the host lacks.
  pkgs="$(apt-get -s install --no-install-recommends "postgresql-${major}" "postgresql-client-${major}" \
    | sed -nE 's/^Inst ([^ ]+) .*/\1/p')"
  [ -n "$pkgs" ] || { echo "::error::install_pg_tools: apt resolved no packages for postgresql-${major}" >&2; exit 1; }
  echo "install_pg_tools: downloading $(printf '%s\n' "$pkgs" | wc -l) packages for postgresql-${major}"
  (cd "$work" && for attempt in 1 2 3; do
    # shellcheck disable=SC2086  # word-split on purpose: one argument per package name
    apt-get download $pkgs && break
    [ "$attempt" -lt 3 ] || { echo "::error::install_pg_tools: apt-get download failed 3 times" >&2; exit 1; }
    sleep $((attempt * 5))
  done)
  stage="$dir/root.$$"
  mkdir -p "$stage"
  for deb in "$work"/*.deb; do dpkg-deb -x "$deb" "$stage"; done
  bindir="$stage/usr/lib/postgresql/${major}/bin"
  for bin in "${BINARIES[@]}"; do
    [ -x "$bindir/$bin" ] || { echo "::error::install_pg_tools: $bin is not in the unpacked postgresql-${major}" >&2; exit 1; }
  done
  rm -rf "$root"
  mv -T "$stage" "$root"
  # psql is the marker host_venv_cache.sh tool-dir tests for, so it is linked in last.
  for bin in initdb pg_ctl postgres createdb psql; do
    ln -sfn "$root/usr/lib/postgresql/${major}/bin/$bin" "$dir/$bin.$$"
    mv -fT "$dir/$bin.$$" "$dir/$bin"
  done
  echo "install_pg_tools: installed postgresql-${major} (${codename}) into the host tool cache"
else
  echo "install_pg_tools: postgresql-${major} served from the host tool cache (0 bytes downloaded)"
fi
# The multiarch library directory the unpacked tree brings (libpq5 and anything else the host lacked).
libs="$(find "$root/usr/lib" -maxdepth 1 -type d -name '*-linux-gnu' 2>/dev/null | head -n1)"
if [ -n "$libs" ]; then
  echo "LD_LIBRARY_PATH=${libs}${LD_LIBRARY_PATH:+:${LD_LIBRARY_PATH}}" >> "${GITHUB_ENV:-/dev/null}"
fi
