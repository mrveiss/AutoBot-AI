# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# The one declaration of the CPU-only torch wheel index, sourced by scripts/setup-ci-parity-env.sh and by
# scripts/lib/hook-python.sh (#22937). The default wheel pulls ~1.6GB of CUDA libraries.
TORCH_CPU_INDEX="https://download.pytorch.org/whl/cpu"
