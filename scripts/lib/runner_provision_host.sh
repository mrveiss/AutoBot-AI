#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Host-wide steps of scripts/provision-runner-host.sh (#23208): the hosted-image package
# list, the tool-cache Python, and the opt-in laptop power step. Sourced.

# Packages the hosted image carries and a shard needs; any gap is a red shard. The second line is what the
# setup-python-suite preflight demands of a self-hosted host (it never runs apt there): the compiler and Python.h, and
# the codec headers of its pillow source build (its PILLOW_DEV_PACKAGES; a repo test keeps the two in step) (#23594).
runner_packages() {
  echo "${RUNNER_APT_PACKAGES:-tesseract-ocr ffmpeg ansible jq build-essential python3-dev pkgconf libjpeg-dev \
zlib1g-dev libwebp-dev libtiff-dev libfreetype-dev liblcms2-dev libopenjp2-7-dev}"
}

check_packages() {
  local pkg
  for pkg in $(runner_packages); do
    if pkg_installed "$pkg"; then ok "package $pkg installed"
    else gap "package $pkg is not installed (the hosted image carries it)"; fi
  done
}

apply_packages() {
  local pkg todo=()
  for pkg in $(runner_packages); do pkg_installed "$pkg" || todo+=("$pkg"); done
  [ "${#todo[@]}" -eq 0 ] && return 0
  $SUDO apt-get update -qq
  DEBIAN_FRONTEND=noninteractive $SUDO apt-get install -y -qq "${todo[@]}"
}

# The tool-cache interpreter must import pip as a job sees it (no LD_LIBRARY_PATH). When the
# OS ships the same libpython3.14, an interpreter that resolves the OS copy loads a
# mismatched stdlib and loses pip, so installation runs with its OWN lib first.
# When RUNNER_TOOLCACHE_PYTHON_VERSION names the required version, only that version's cache counts (another cached
# python does not satisfy it, and stays in place); without it, every cached python is judged.
toolcache_pythons() {
  local want="${RUNNER_TOOLCACHE_PYTHON_VERSION:-}"
  if [ -n "$want" ]; then
    [ -d "$(tool_cache_dir)/Python/$want/x64" ] && echo "$(tool_cache_dir)/Python/$want/x64"
    return 0
  fi
  ls -d "$(tool_cache_dir)"/Python/*/x64 2>/dev/null || true
}

check_toolcache_python() {
  local x64 found=0
  for x64 in $(toolcache_pythons); do
    found=1
    if "$x64/bin/python" -c 'import pip' >/dev/null 2>&1; then ok "tool-cache python $x64 imports pip"
    else gap "tool-cache python $x64 cannot import pip (libpython resolved from the OS?)"; fi
  done
  [ "$found" -eq 1 ] || gap "no tool-cache python ${RUNNER_TOOLCACHE_PYTHON_VERSION:-*} under $(tool_cache_dir)/Python"
}

# True when every tool-cache python imports pip as a job sees it (and at least one exists).
toolcache_python_healthy() {
  local x64
  [ -n "$(toolcache_pythons)" ] || return 1
  for x64 in $(toolcache_pythons); do
    "$x64/bin/python" -c 'import pip' >/dev/null 2>&1 || return 1
  done
}

# Copy (path) or download (https) the archive to $2 -- never straight into tar, so it can be verified first.
fetch_toolcache_archive() {
  case "$1" in
    https://*) curl -fsSL -o "$2" "$1" ;;
    *) cp -- "$1" "$2" ;;
  esac
}

# Extract the archive $1 into $3 only when its SHA-256 equals the pinned $2.
install_toolcache_archive() {
  local archive="$1" want="$2" dest="$3" tmp got rc=0
  tmp="$(mktemp)"
  if ! fetch_toolcache_archive "$archive" "$tmp"; then
    bad "tool-cache python: could not fetch $archive"; rc=1
  else
    got="$(sha256sum "$tmp" | awk '{print $1}')"
    if [ "${got,,}" != "${want,,}" ]; then
      bad "tool-cache python: archive sha256 $got does not match RUNNER_TOOLCACHE_PYTHON_SHA256; not extracting"; rc=1
    else
      $SUDO tar -xzf "$tmp" -C "$dest" || rc=$?
    fi
  fi
  rm -f "$tmp"
  return "$rc"
}

# RUNNER_TOOLCACHE_PYTHON_ARCHIVE is a python-versions tarball (path or https URL), RUNNER_TOOLCACHE_PYTHON_VERSION
# its full version and RUNNER_TOOLCACHE_PYTHON_SHA256 the archive's pinned digest; without all three nothing is
# installed (an unverified download is never unpacked into the tool cache). A tool-cache python that cannot import
# pip is reinstalled over, not left in place.
apply_toolcache_python() {
  toolcache_python_healthy && return 0
  local archive="${RUNNER_TOOLCACHE_PYTHON_ARCHIVE:-}" ver="${RUNNER_TOOLCACHE_PYTHON_VERSION:-}"
  local sha="${RUNNER_TOOLCACHE_PYTHON_SHA256:-}"
  if [ -z "$archive" ] || [ -z "$ver" ] || [ -z "$sha" ]; then
    bad "tool-cache python: set RUNNER_TOOLCACHE_PYTHON_ARCHIVE, RUNNER_TOOLCACHE_PYTHON_VERSION and RUNNER_TOOLCACHE_PYTHON_SHA256 (the pinned digest)"
    return 1
  fi
  local dest; dest="$(tool_cache_dir)/Python/$ver/x64"
  $SUDO mkdir -p "$dest"
  install_toolcache_archive "$archive" "$sha" "$dest" || return 1
  $SUDO env "LD_LIBRARY_PATH=$dest/lib" "$dest/bin/python" -m ensurepip --upgrade || return 1  # the marker below says the bootstrap worked
  $SUDO touch "$(tool_cache_dir)/Python/$ver/x64.complete"
}

power_conf() { echo "${RUNNER_LOGIND_DIR:-/etc/systemd/logind.conf.d}/10-autobot-no-sleep.conf"; }
dconf_conf() { echo "${RUNNER_DCONF_DIR:-/etc/dconf/db/local.d}/00-autobot-no-sleep"; }
sleep_targets() { echo "sleep.target suspend.target hibernate.target hybrid-sleep.target"; }

logind_content() {
  printf '%s\n' '[Login]' HandleLidSwitch=ignore HandleLidSwitchExternalPower=ignore \
    HandleLidSwitchDocked=ignore IdleAction=ignore
}

dconf_content() {
  printf '%s\n' '[org/gnome/settings-daemon/plugins/power]' \
    "sleep-inactive-ac-type='nothing'" "sleep-inactive-battery-type='nothing'"
}

check_laptop_power() {
  local t
  [ "$(cat "$(power_conf)" 2>/dev/null)" = "$(logind_content)" ] \
    && ok "laptop: logind ignores the lid and idle" || gap "laptop: logind drop-in $(power_conf) missing or stale"
  [ "$(cat "$(dconf_conf)" 2>/dev/null)" = "$(dconf_content)" ] \
    && ok "laptop: desktop power manager never sleeps" \
    || gap "laptop: desktop power manager file $(dconf_conf) missing or stale"
  for t in $(sleep_targets); do
    [ "$(systemctl is-enabled "$t" 2>/dev/null)" = masked ] \
      && ok "laptop: $t masked" || gap "laptop: $t is not masked"
  done
}

apply_laptop_power() {
  put_file "$(power_conf)" "$(logind_content)"
  put_file "$(dconf_conf)" "$(dconf_content)"
  command -v dconf >/dev/null 2>&1 && $SUDO dconf update
  # shellcheck disable=SC2046
  $SUDO systemctl mask $(sleep_targets)
  $SUDO systemctl reload systemd-logind 2>/dev/null || warn "logind not reloaded: it applies at next restart"
}
