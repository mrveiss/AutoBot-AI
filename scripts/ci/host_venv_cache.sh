#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Keep the python-suite virtualenvs on a self-hosted runner's own disk, shared by every runner on the
# host, instead of an actions/cache download and upload per job (#22912). GitHub-hosted runners never
# run this: the setup-python-suite action calls it only when runner.environment is self-hosted.
#
# Usage: host_venv_cache.sh lookup  KIND KEY        GITHUB_OUTPUT gets hit=true|false and venv=PATH
#        host_venv_cache.sh publish KIND KEY VENV   seal VENV, link it in as KEY, evict old keys
#        host_venv_cache.sh pip-cache               GITHUB_ENV gets PIP_CACHE_DIR, the host's download cache
#
# Layout under $CI_HOST_CACHE_ROOT/venvs/KIND: KEY is a symlink to KEY.d-<build id>, the venv itself.
# A venv records absolute paths (console-script shebangs), so it is built at its final path and never
# moved; publishing renames a new symlink onto KEY, so a reader sees either no venv or a sealed one,
# never a partial build. Concurrent builders of one key are tolerated: the first to publish wins under
# the per-KIND lock, and the loser keeps its own copy for its job, removed later as unpublished.
# KEY.used is touched on every use. Eviction keeps the CI_HOST_CACHE_KEEP most recently used keys and
# never drops one used within CI_HOST_CACHE_MIN_AGE_S, so a job still running on an older key keeps it.
#
# Isolation (#22910): only trusted runs reach the host. A published venv is sealed read-only with a digest of
# every file in it (contents, bin/ included, and symlink targets) recorded; a lookup whose digest no longer
# matches, or whose link target is not a complete sealed venv, is a miss and the link is dropped, so a mutated
# venv is rebuilt, never reused. The setup action also publishes only from push-to-main and merge_group runs.
# pip's download cache lives beside it (PIP_CACHE_DIR), so a miss only downloads what no earlier build fetched.

set -euo pipefail

# Canonical (`pwd -P`), so a build path compares equal to a link target read back.
mkdir -p "${CI_HOST_CACHE_ROOT:-$HOME/.cache/autobot-ci}"
CACHE_ROOT=$(cd "${CI_HOST_CACHE_ROOT:-$HOME/.cache/autobot-ci}" && pwd -P)
readonly CACHE_ROOT
readonly KEEP="${CI_HOST_CACHE_KEEP:-3}"
readonly MIN_AGE_S="${CI_HOST_CACHE_MIN_AGE_S:-21600}"
readonly LOCK_WAIT_S="${CI_HOST_CACHE_LOCK_WAIT_S:-600}"
readonly DIGEST_FILE=.autobot-tree.sha256

usage() { echo "usage: $0 lookup KIND KEY | publish KIND KEY VENV | pip-cache" >&2; exit 2; }
emit() { printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT:-/dev/null}"; }
# tree_digest VENV: sha256 over every file's content and every symlink's target, never running the venv's code.
tree_digest() {
  (
    cd "$1"
    find . -path "./$DIGEST_FILE" -prune -o \( -type f -o -type l \) -print0 | LC_ALL=C sort -z |
      while IFS= read -r -d '' f; do
        if [ -L "$f" ]; then
          printf 'L %s %s\n' "$f" "$(readlink "$f")"
        else
          printf 'F %s %s\n' "$f" "$(sha256sum < "$f")"
        fi
      done | sha256sum | cut -d' ' -f1
  )
}
age_s() { echo $(( $(date +%s) - $(stat -c %Y "$1") )); }
# link_target LINK: the build LINK names; links always hold a bare sibling name.
link_target() { local t; t=$(readlink "$1") || return 1; printf '%s/%s' "$(dirname "$1")" "$t"; }
remove_tree() { [ -d "$1" ] || return 0; chmod -R u+w "$1"; rm -rf "$1"; }

# locked DIR CMD...: run CMD holding DIR's lock, failing loudly if it is not free within LOCK_WAIT_S.
locked() {
  local dir=$1
  shift
  (
    flock -w "$LOCK_WAIT_S" 9 || {
      echo "::error title=host venv cache lock::waited ${LOCK_WAIT_S}s for the $(basename "$dir") lock (#22912)" >&2
      exit 1
    }
    "$@"
  ) 9>"$dir/.lock"
}

# sealed_target LINK: print the venv LINK points at when it is complete and unchanged since sealing; an invalid
# link (no interpreter, no digest, or a digest mismatch) is removed under the lock so it is rebuilt, never kept.
sealed_target() {
  local link=$1 target
  target=$(link_target "$link") || return 1
  if [ -x "$target/bin/python" ] && [ -f "$target/$DIGEST_FILE" ]; then
    [ "$(tree_digest "$target" || true)" = "$(cat "$target/$DIGEST_FILE")" ] && { printf '%s' "$target"; return 0; }
    echo "::warning title=host venv changed after sealing::$(basename "$link") no longer matches" \
      "its recorded contents; rebuilding (#22912)" >&2
  else
    echo "::warning title=host venv incomplete::$(basename "$link") has no interpreter or digest;" \
      "rebuilding (#22912)" >&2
  fi
  locked "$(dirname "$link")" rm -f "$link"
  return 1
}

# pip_cache: every later pip call in the job reads and fills the host's download cache.
pip_cache() {
  mkdir -p "$CACHE_ROOT/pip"
  printf 'PIP_CACHE_DIR=%s\n' "$CACHE_ROOT/pip" >> "${GITHUB_ENV:-/dev/null}"
  echo "pip cache verdict: host download cache -- a wheel any earlier job on this host fetched is not downloaded again"
}

lookup() {
  local kind=$1 key=$2 dir target
  dir="$CACHE_ROOT/venvs/$kind"
  mkdir -p "$dir"
  pip_cache
  if target=$(sealed_target "$dir/$key"); then
    touch "$dir/$key.used"
    echo "venv cache: hit (host) key=$key build=$(basename "$target") -- 0 bytes downloaded"
    emit hit true
    emit venv "$target"
    return 0
  fi
  target="$dir/$key.d-${GITHUB_RUN_ID:-0}-${GITHUB_RUN_ATTEMPT:-0}-$$-$RANDOM"
  echo "venv cache: miss (host) key=$key -- building $(basename "$target"); pip reuses the host download cache"
  emit hit false
  emit venv "$target"
}

# link_in DIR KEY VENV: make KEY point at VENV unless a concurrent job already published KEY.
link_in() {
  local dir=$1 key=$2 venv=$3
  if [ -L "$dir/$key" ]; then
    echo "venv cache: key=$key was published by a concurrent job; this job keeps its own build"
  else
    ln -s "$(basename "$venv")" "$dir/$key.tmp-$$"
    mv -T "$dir/$key.tmp-$$" "$dir/$key" || { rm -f "$dir/$key.tmp-$$"; return 1; }
    echo "venv cache: published (host) key=$key build=$(basename "$venv")"
  fi
  touch "$dir/$key.used"
  evict "$dir"
}

# evict DIR: keep the KEEP most recently used keys; drop older ones not used within MIN_AGE_S.
evict() {
  local dir=$1 used n=0
  while IFS= read -r used; do
    n=$((n + 1))
    [ "$n" -gt "$KEEP" ] && [ "$(age_s "$used")" -ge "$MIN_AGE_S" ] || continue
    drop_key "${used%.used}"
  done < <(ls -1t "$dir"/*.used 2>/dev/null || true)
  drop_unpublished "$dir"
}

drop_key() {
  local key=$1 target=''
  [ -L "$key" ] && target=$(link_target "$key")
  rm -f "$key" "$key.used"
  case "$target" in "$(dirname "$key")"/*.d-*) remove_tree "$target" ;; esac
  echo "venv cache: evicted key=$(basename "$key")"
}

# drop_unpublished DIR: remove builds no key points at (a failed, cancelled or race-losing build).
drop_unpublished() {
  local dir=$1 build link live=''
  for link in "$dir"/*; do
    [ -L "$link" ] && live+="$(link_target "$link")"$'\n'
  done
  for build in "$dir"/*.d-*; do
    [ -d "$build" ] || continue
    grep -qxF "$build" <<<"$live" && continue
    [ "$(age_s "$build")" -ge "$MIN_AGE_S" ] || continue
    remove_tree "$build"
    echo "venv cache: removed unpublished build $(basename "$build")"
  done
}

publish() {
  local kind=$1 key=$2 venv=$3 dir
  dir="$CACHE_ROOT/venvs/$kind"
  if [ "$(dirname "$venv")" != "$dir" ]; then
    echo "::error::$(basename "$venv") is not a build of the $kind cache" >&2
    exit 1
  fi
  tree_digest "$venv" > "$venv/$DIGEST_FILE"
  chmod -R a-w "$venv"
  locked "$dir" link_in "$dir" "$key" "$venv"
}

valid() { [[ $1 =~ ^[A-Za-z0-9._-]+$ ]] || { echo "invalid name: $1" >&2; exit 2; }; }

main() {
  case "${1:-}" in
    lookup) [ $# -eq 3 ] || usage; valid "$2"; valid "$3"; lookup "$2" "$3" ;;
    publish) [ $# -eq 4 ] || usage; valid "$2"; valid "$3"; publish "$2" "$3" "$4" ;;
    pip-cache) [ $# -eq 1 ] || usage; pip_cache ;;
    *) usage ;;
  esac
}

main "$@"
