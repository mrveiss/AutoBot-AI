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
#        host_venv_cache.sh npm-cache               GITHUB_ENV gets npm_config_cache (#22924)
#        host_venv_cache.sh pre-commit-cache        GITHUB_ENV gets PRE_COMMIT_HOME, the host's hook environments
#        host_venv_cache.sh tool-dir NAME VERSION   GITHUB_OUTPUT gets dir and hit; dir joins PATH
#        host_venv_cache.sh mypy-restore KEY PREFIX DEST   copy the host's mypy cache KEY (else the newest key
#                                                   starting PREFIX) into DEST; GITHUB_OUTPUT gets hit=exact|partial|miss
#        host_venv_cache.sh mypy-save KEY SRC       replace the host's mypy cache KEY with SRC, evict old keys (#22918)
#
# Layout under $CI_HOST_CACHE_ROOT/venvs/KIND: KEY is a symlink to KEY.d-<build id>, the venv itself.
# A venv records absolute paths (console-script shebangs), so it is built at its final path and never
# moved; publishing renames a new symlink onto KEY, so a reader sees either no venv or a sealed one,
# never a partial build. Build lock (#23660): a miss by a job that will publish (CI_HOST_CACHE_PUBLISH=true) holds
# KEY.build.lock until publish, and other misses on KEY wait for it, at most CI_HOST_CACHE_BUILD_WAIT_S, so publishing
# jobs build a key once per host. A job that will not publish and finds no build running builds unlocked; so does one
# that waited that long. repo_tests/ci_venv_cache_trust_boundary_test.py lists the pool callers that do not publish.
# The first to publish wins under the per-KIND lock; a loser keeps its own copy for its job, removed as unpublished.
# KEY.used is touched on every use. Eviction keeps the CI_HOST_CACHE_KEEP most recently used keys and
# never drops one used within CI_HOST_CACHE_MIN_AGE_S, so a job still running on an older key keeps it.
# A build no key points at is removed at that same age, by a publish and by every lookup (#23938): a kind that
# never publishes has no other moment for it, and a killed job cannot clean up after itself.
#
# Isolation (#22910): only trusted runs reach the host (push to main, merge_group, same-repo dispatch); forks and
# pull_request code never do. The seal defends against ACCIDENTAL mutation and corruption, not a malicious same-repo
# job: a published venv is read-only, with a metadata digest (path, type, size, mtime, mode, link target) that a lookup
# compares in one find, and a full content record (sha256 per file, link targets) kept as the audit trail. A venv whose
# metadata no longer matches, or whose link target is not a complete sealed venv, is a miss and the link is dropped.
# A same-size, same-mtime content edit by a same-uid trusted job is not caught at lookup, by design.
# The setup action publishes only when its caller passes trusted=true (a ci.yml `changes` verdict, #23081): a
# push to main, a merge_group run or a same-repo workflow_dispatch of a pull request branch; never a pull_request
# event, never a fork (#22944). The key also hashes this script and the setup action, so a branch that changes how a
# venv is built seals it under its own key, not the one main restores.
# pip's download cache lives beside it (PIP_CACHE_DIR), so a miss only downloads what no earlier build fetched.

set -euo pipefail

# Canonical (`pwd -P`), so a build path compares equal to a link target read back.
mkdir -p "${CI_HOST_CACHE_ROOT:-$HOME/.cache/autobot-ci}"
CACHE_ROOT=$(cd "${CI_HOST_CACHE_ROOT:-$HOME/.cache/autobot-ci}" && pwd -P)
readonly CACHE_ROOT
readonly KEEP="${CI_HOST_CACHE_KEEP:-3}"
readonly MIN_AGE_S="${CI_HOST_CACHE_MIN_AGE_S:-21600}"
readonly LOCK_WAIT_S="${CI_HOST_CACHE_LOCK_WAIT_S:-600}"
readonly BUILD_WAIT_S="${CI_HOST_CACHE_BUILD_WAIT_S:-600}"
readonly BUILD_HOLD_S="${CI_HOST_CACHE_BUILD_HOLD_S:-1800}"
readonly DIGEST_FILE=.autobot-tree.sha256
readonly CONTENT_FILE=.autobot-content.sha256

usage() {
  echo "usage: $0 lookup KIND KEY | publish KIND KEY VENV | pip-cache | npm-cache | pre-commit-cache" \
    "| tool-dir NAME VERSION | mypy-restore KEY PREFIX DEST | mypy-save KEY SRC" >&2
  exit 2
}
emit() { printf '%s=%s\n' "$1" "$2" >> "${GITHUB_OUTPUT:-/dev/null}"; }
# Two records live in a sealed venv's root. The lookup digest is cheap: one find, no file read. The content record is
# the audit trail: every file's sha256 and every symlink target, hashed in parallel once, at publish.
# meta_digest VENV: sha256 over path, type, size, mtime, mode and link target of everything below the root.
meta_digest() {
  (
    cd "$1"
    find . -mindepth 1 \( -name "$DIGEST_FILE" -o -name "$CONTENT_FILE" \) -prune -o \
      -printf '%P %y %s %T@ %m %l\n' | LC_ALL=C sort | sha256sum | cut -d' ' -f1
  )
}
# content_record VENV: one line per file (sha256) and per symlink (target), sorted, parallel across the cores.
content_record() {
  (
    cd "$1"
    find . \( -name "$DIGEST_FILE" -o -name "$CONTENT_FILE" \) -prune -o -type f -print0 | LC_ALL=C sort -z |
      xargs -0 -r -P"$(nproc)" -n200 sha256sum | LC_ALL=C sort -k2
    find . \( -name "$DIGEST_FILE" -o -name "$CONTENT_FILE" \) -prune -o -type l -printf 'L %p %l\n' | LC_ALL=C sort
  )
}
# seal VENV: record the content hashes, make it read-only, then record the metadata digest lookups compare.
seal() {
  local venv=$1
  content_record "$venv" > "$venv/$CONTENT_FILE"
  chmod -R a-w "$venv"
  chmod u+w "$venv"
  meta_digest "$venv" > "$venv/$DIGEST_FILE"
  chmod a-w "$venv" "$venv/$DIGEST_FILE" "$venv/$CONTENT_FILE"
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

# drop_link LINK TARGET: under the lock, remove LINK only if it still names TARGET; a concurrent job may have
# re-published the key since this one read it, and that fresh venv must stay. The build's age starts again here,
# because a job may still be running on it (#23938).
drop_link() {
  local link=$1 target=$2
  if [ "$(link_target "$link" 2>/dev/null || true)" = "$target" ]; then
    if [ -d "$target" ]; then touch "$target"; fi
    rm -f "$link"
  fi
}

# sealed_target LINK: print the venv LINK points at when it is complete and unchanged since sealing; an invalid
# link (no interpreter, no digest, or a digest mismatch) is removed under the lock so it is rebuilt, never kept.
sealed_target() {
  local link=$1 target
  target=$(link_target "$link") || return 1
  if [ -x "$target/bin/python" ] && [ -f "$target/$DIGEST_FILE" ]; then
    [ "$(meta_digest "$target" || true)" = "$(cat "$target/$DIGEST_FILE")" ] && { printf '%s' "$target"; return 0; }
    echo "::warning title=host venv changed after sealing::$(basename "$link") no longer matches" \
      "its recorded metadata; rebuilding (#22912)" >&2
  else
    echo "::warning title=host venv incomplete::$(basename "$link") has no interpreter or digest;" \
      "rebuilding (#22912)" >&2
  fi
  locked "$(dirname "$link")" drop_link "$link" "$target"
  return 1
}

# pip_cache: every later pip call in the job reads and fills the host's download cache.
# env_cache VAR SUBDIR WHAT: point VAR at a persistent per-host directory for every later step of the job (#22924).
env_cache() {
  mkdir -p "$CACHE_ROOT/$2"
  printf '%s=%s\n' "$1" "$CACHE_ROOT/$2" >> "${GITHUB_ENV:-/dev/null}"
  echo "$3 cache verdict: host download cache -- nothing an earlier job on this host fetched is downloaded again"
}
pip_cache() { env_cache PIP_CACHE_DIR pip pip; }
npm_cache() { env_cache npm_config_cache npm npm; }
pre_commit_cache() { env_cache PRE_COMMIT_HOME pre-commit pre-commit; }

# tool_dir NAME VERSION: a per-version directory for one downloaded binary, on PATH for the later steps. hit=true when
# it already holds an executable NAME. The installer writes NAME there by rename, so a reader never sees a partial file.
tool_dir() {
  local dir="$CACHE_ROOT/tools/$1/$2"
  mkdir -p "$dir"
  printf '%s\n' "$dir" >> "${GITHUB_PATH:-/dev/null}"
  emit dir "$dir"
  if [ -x "$dir/$1" ]; then emit hit true; else emit hit false; fi
}

# --- mypy incremental cache (#22918) -----------------------------------------------------------------------------
# The self-hosted counterpart of the hosted `.mypy_cache` actions/cache: KEY is a directory under $CACHE_ROOT/mypy.
# A job never runs mypy ON the shared copy (two runner services share the host and mypy does not promise concurrent
# writers): restore copies a key into the workspace and save replaces KEY with the job's cache, both under the lock.
# KEY hashes the workflow and requirements, not the sources, so every save replaces it. The restore-keys behaviour is
# PREFIX: the newest key beginning with it seeds a miss; mypy re-checks any file whose own hash changed.
mypy_dir() { echo "$CACHE_ROOT/mypy"; }

# newest_mypy_key DIR PREFIX: the most recently used key under DIR whose name starts with PREFIX, or nothing.
newest_mypy_key() {
  local dir=$1 prefix=$2 key
  while IFS= read -r key; do
    case "$(basename "$key")" in "$prefix"*) printf '%s' "$key"; return 0 ;; esac
  done < <(ls -1dt "$dir"/*/ 2>/dev/null | sed 's|/$||' || true)
  return 0
}

# mypy_seed DIR KEY PREFIX DEST: under the lock, so a save or an eviction cannot remove the source while it is copied.
mypy_seed() {
  local dir=$1 key=$2 prefix=$3 dest=$4 src verdict=miss
  if [ -d "$dir/$key" ]; then
    src="$dir/$key" verdict=exact
  else
    src=$(newest_mypy_key "$dir" "$prefix")
    [ -z "$src" ] || verdict=partial
  fi
  if [ "$verdict" != miss ]; then
    mkdir -p "$dest"
    touch "$src"  # first: a key in use is never the one an eviction drops
    cp -a "$src/." "$dest/"
  fi
  echo "mypy cache verdict: $verdict (host) key=$key -- $( [ "$verdict" = miss ] && echo 'a cold run' || echo "seeded from $(basename "$src")")"
  emit hit "$verdict"
}

mypy_restore() {
  local dir
  dir=$(mypy_dir)
  mkdir -p "$dir"
  locked "$dir" mypy_seed "$dir" "$1" "$2" "$3"
}

# mypy_keep DIR: keep the KEEP most recently used keys; drop older ones not used within MIN_AGE_S, and the
# temporary directories a killed save left behind.
mypy_keep() {
  local dir=$1 key tmp n=0
  while IFS= read -r key; do
    n=$((n + 1))
    [ "$n" -gt "$KEEP" ] && [ "$(age_s "$key")" -ge "$MIN_AGE_S" ] || continue
    rm -rf "$key"
    echo "mypy cache: evicted key=$(basename "$key")"
  done < <(ls -1dt "$dir"/*/ 2>/dev/null | sed 's|/$||' || true)
  for tmp in "$dir"/.tmp-*; do
    if [ -d "$tmp" ] && [ "$(age_s "$tmp")" -ge "$MIN_AGE_S" ]; then rm -rf "$tmp"; fi
  done
}

# mypy_publish DIR KEY SRC: copy SRC beside KEY, then swap it in by two renames.
mypy_publish() {
  local dir=$1 key=$2 src=$3 tmp="$1/.tmp-$2-$$" old="$1/.tmp-old-$2-$$"
  rm -rf "$tmp" "$old"
  cp -a "$src" "$tmp"
  if [ -d "$dir/$key" ]; then mv -T "$dir/$key" "$old"; fi
  mv -T "$tmp" "$dir/$key"
  touch "$dir/$key"
  rm -rf "$old"
  echo "mypy cache: published (host) key=$key"
  mypy_keep "$dir"
}

mypy_save() {
  local key=$1 src=$2 dir
  dir=$(mypy_dir)
  mkdir -p "$dir"
  if [ ! -d "$src" ]; then
    echo "::error title=mypy cache::$src does not exist, so there is no cache to keep (#22918)" >&2
    exit 1
  fi
  locked "$dir" mypy_publish "$dir" "$key" "$src"
}

# build_marker BUILD: the file that keeps BUILD's key lock held; in the job's own temp directory.
build_marker() { printf '%s/%s.building' "${RUNNER_TEMP:-$(dirname "$1")}" "$(basename "$1")"; }
hold_while_marked() { while [ -e "$1" ] && [ "$SECONDS" -lt "$2" ]; do sleep 1 8>&-; done; }

# build_turn LOCK: take a key's build lock on fd 8, waiting while another job on this host builds that key.
# Returns 1 when BUILD_WAIT_S passes first; the job then builds its own copy.
build_turn() {
  exec 8>"$1"
  flock -n 8 && return 0
  echo "venv cache: another job on this host is building this key; waiting up to ${BUILD_WAIT_S}s"
  flock -w "$BUILD_WAIT_S" 8 && return 0
  echo "::warning title=host venv build lock::waited ${BUILD_WAIT_S}s; this job builds its own copy (#23660)" >&2
  return 1
}

# hold_build_lock BUILD: the lock must outlive this step, so a background process keeps fd 8 open until
# publish removes the marker or BUILD_HOLD_S passes. The kernel releases it if that process dies, which is
# what happens when the runner ends a job and its leftover processes. The marker holds the process id.
hold_build_lock() {
  local marker
  marker=$(build_marker "$1")
  : > "$marker"
  hold_while_marked "$marker" $((SECONDS + BUILD_HOLD_S)) </dev/null >/dev/null 2>&1 &
  printf '%s\n' "$!" > "$marker"
}

hit() {
  local dir=$1 key=$2 target=$3
  touch "$dir/$key.used"
  echo "venv cache: hit (host) key=$key build=$(basename "$target") -- 0 bytes downloaded"
  emit hit true
  emit venv "$target"
}

# miss DIR KEY LOCKED: name a fresh build path; keep the key's lock when this job will publish it.
miss() {
  local target="$1/$2.d-${GITHUB_RUN_ID:-0}-${GITHUB_RUN_ATTEMPT:-0}-$$-$RANDOM"
  echo "venv cache: miss (host) key=$2 -- building $(basename "$target"); pip reuses the host download cache"
  if [ "$3" = true ] && [ "${CI_HOST_CACHE_PUBLISH:-false}" = true ]; then hold_build_lock "$target"; fi
  emit hit false
  emit venv "$target"
}

lookup() {
  local kind=$1 key=$2 dir target got_lock=false
  dir="$CACHE_ROOT/venvs/$kind"
  mkdir -p "$dir"
  sweep_unpublished "$dir"  # first: on a full disk the writes below would end the job before it freed anything
  pip_cache
  if target=$(sealed_target "$dir/$key"); then
    hit "$dir" "$key" "$target"
    return 0
  fi
  if build_turn "$dir/$key.build.lock"; then
    got_lock=true
    # Published while this job waited for the lock.
    if target=$(sealed_target "$dir/$key"); then
      hit "$dir" "$key" "$target"
      return 0
    fi
  fi
  miss "$dir" "$key" "$got_lock"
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
    if remove_tree "$build"; then
      echo "venv cache: removed unpublished build $(basename "$build")"
    else
      echo "::warning title=host venv clean-up::could not remove $(basename "$build") (#23938)" >&2
    fi
  done
}

# sweep_unpublished DIR: drop_unpublished for a lookup. When another job holds DIR's lock this one does not wait: the
# next lookup or publish removes what is left.
sweep_unpublished() {
  (
    flock -n 9 || exit 0
    drop_unpublished "$1"
  ) 9>"$1/.lock"
}

publish() {
  local kind=$1 key=$2 venv=$3 dir
  dir="$CACHE_ROOT/venvs/$kind"
  if [ "$(dirname "$venv")" != "$dir" ]; then
    echo "::error::$(basename "$venv") is not a build of the $kind cache" >&2
    exit 1
  fi
  seal "$venv"
  locked "$dir" link_in "$dir" "$key" "$venv"
  rm -f "$(build_marker "$venv")"  # releases the key's build lock to the jobs waiting on it
}

valid() { [[ $1 =~ ^[A-Za-z0-9._-]+$ ]] || { echo "invalid name: $1" >&2; exit 2; }; }

main() {
  case "${1:-}" in
    lookup) [ $# -eq 3 ] || usage; valid "$2"; valid "$3"; lookup "$2" "$3" ;;
    publish) [ $# -eq 4 ] || usage; valid "$2"; valid "$3"; publish "$2" "$3" "$4" ;;
    pip-cache) [ $# -eq 1 ] || usage; pip_cache ;;
    npm-cache) [ $# -eq 1 ] || usage; npm_cache ;;
    pre-commit-cache) [ $# -eq 1 ] || usage; pre_commit_cache ;;
    mypy-restore) [ $# -eq 4 ] || usage; valid "$2"; valid "$3"; mypy_restore "$2" "$3" "$4" ;;
    mypy-save) [ $# -eq 3 ] || usage; valid "$2"; mypy_save "$2" "$3" ;;
    tool-dir) [ $# -eq 3 ] || usage; valid "$2"; valid "$3"; tool_dir "$2" "$3" ;;
    *) usage ;;
  esac
}

main "$@"
