#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# Put `pre-commit` on PATH for a job that runs `git commit` in the repo checkout (#23424).
# A self-hosted workspace keeps .git/hooks between jobs, and the repo's pre-commit hook there exits 1
# without the binary. Hooks must run, never --no-verify.
#
# It installs into a per-job venv under $RUNNER_TEMP, never into the job's interpreter: on a self-hosted
# host that interpreter may be the sealed, host-shared python-suite venv (#22912) or the shared tool
# cache, and neither may be changed by one job. Only the `pre-commit` script is linked onto PATH, so the
# job's own `python` is not shadowed.
#
# Usage: install_pre_commit.sh   (needs RUNNER_TEMP and GITHUB_PATH, both set by the runner)
set -euo pipefail

venv="${RUNNER_TEMP}/pre-commit-venv"
bin_dir="${RUNNER_TEMP}/pre-commit-bin"
python3 -m venv "${venv}"
"${venv}/bin/python" -m pip install --quiet pre-commit
mkdir -p "${bin_dir}"
ln -sf "${venv}/bin/pre-commit" "${bin_dir}/pre-commit"
echo "${bin_dir}" >> "${GITHUB_PATH}"
