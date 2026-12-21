#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# An overlay virtualenv on top of the shared suite venv (#22943). The shared venv is restored from a content-keyed
# cache (or sealed read-only on a self-hosted host) and must stay exactly as it was built; a job that needs extra
# packages installs them into this overlay instead. The overlay sees the shared venv through a .pth file that
# calls site.addsitedir, so a package the shared venv already satisfies is not installed again, and its own
# site-packages come first.
#
# Usage: overlay_venv.sh     run after setup-python-suite; a later pip step
#                            (python -m pip, install verb) lands in the overlay.
# Idempotent: a second call in the same job is a no-op.

set -euo pipefail

OVERLAY="${RUNNER_TEMP:?RUNNER_TEMP is not set}/overlay-venv"
readonly OVERLAY

if [ -x "$OVERLAY/bin/python" ]; then
  echo "overlay virtualenv already present at $OVERLAY"
  exit 0
fi

shared_site=$(python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
python -m venv "$OVERLAY"
overlay_site=$("$OVERLAY/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
# addsitedir, not a bare path: it also processes the shared site-packages' own .pth files (namespace packages,
# editable installs, distutils-precedence), which a bare path entry would leave inert.
printf "import site; site.addsitedir(r'%s')\n" "$shared_site" > "$overlay_site/shared-suite-venv.pth"
echo "$OVERLAY/bin" >> "${GITHUB_PATH:-/dev/null}"
echo "overlay virtualenv at $OVERLAY over $shared_site"
