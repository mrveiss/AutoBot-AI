#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Local test run over the components' tests/ suites listed below (unit, integration, performance, then
# the SLM backend and NPU worker suites), then the service-auth verifier, each into a timestamped
# results directory.
# Usage: bash autobot-infrastructure/shared/scripts/run-all-tests.sh
#
# #22783: the suites live per component (there is no repo-root tests/ tree any more), so the phases
# name each component's test directory. A directory that does not exist is reported and counted as a
# failure, so a moved suite can never be skipped silently. Colocated *_test.py files outside these
# tests/ directories are not run here; CI's test runner covers them and remains the gate.
#
# Each pytest run picks up the nearest pytest.ini above its directory: the autobot-infrastructure/shared
# suites use autobot-infrastructure/shared/tests/pytest.ini, every other suite the repo root's. PYTHONPATH
# below is the root pytest.ini `pythonpath` minus .claude/skills/claims-audit (no suite run here needs it), in
# the same order (libs/autobot-sdk-python stays last), so the verifier and the shared suites import alike.

set -u

# #13149: this defaulted to the deployed install, so running it from a checkout
# read or wrote the LIVE install instead of this tree. The shared helper resolves
# the root from this file's own location; AUTOBOT_PROJECT_ROOT still overrides.
# shellcheck source=scripts/lib/project_root.sh
source "$(dirname "${BASH_SOURCE[0]}")/../../../scripts/lib/project_root.sh"
cd "${PROJECT_ROOT}" || exit 1
ROOT_PYTHONPATH="${PROJECT_ROOT}:${PROJECT_ROOT}/autobot-backend:${PROJECT_ROOT}/autobot_shared"
ROOT_PYTHONPATH="${ROOT_PYTHONPATH}:${PROJECT_ROOT}/pipeline-scripts:${PROJECT_ROOT}/libs/autobot-sdk-python"
export PYTHONPATH="${ROOT_PYTHONPATH}${PYTHONPATH:+:${PYTHONPATH}}"

# The suites, phase by phase: "<component> <test dir relative to the component>".
UNIT_SUITES=("autobot-backend tests/unit" "autobot-infrastructure/shared tests/unit")
INTEGRATION_SUITES=("autobot-backend tests/integration" "autobot-infrastructure/shared tests/integration")
PERFORMANCE_SUITES=("autobot-infrastructure/shared tests/performance")
COMPONENT_SUITES=("autobot-slm-backend tests" "autobot-npu-worker tests")
SERVICE_AUTH_VERIFIER="autobot-infrastructure/shared/scripts/verify-service-auth.py"

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
RESULT_DIR="${PROJECT_ROOT}/tests/results/comprehensive_test_${TIMESTAMP}"  # gitignored (**/tests/results/)
mkdir -p "$RESULT_DIR"
FAILED=0
START_TIME=$(date +%s)

banner() {
    echo "╔════════════════════════════════════════╗"
    printf '║ %-38s ║\n' "$1"
    echo "╚════════════════════════════════════════╝"
    echo ""
}

# run_suite PHASE COMPONENT DIR [extra pytest args...]: one component's suite, JUnit XML per suite.
run_suite() {
    local phase=$1 component=$2 dir=$3
    shift 3
    local target="${component}/${dir}"
    local name
    name="${phase}_$(echo "$target" | tr '/-' '__')"
    if [ ! -d "$target" ]; then
        echo "❌ $target does not exist; update this script's suite list (#22783)"
        FAILED=$((FAILED + 1))
        return
    fi
    echo "📋 ${phase}: ${target}"
    python3 -m pytest "$target" -v --tb=short --junitxml="$RESULT_DIR/${name}.xml" "$@" || FAILED=$((FAILED + 1))
    echo ""
}

run_phase() {
    local phase=$1
    shift
    local suite
    for suite in "$@"; do
        # shellcheck disable=SC2086  # "<component> <dir>" splits into two arguments on purpose
        run_suite "$phase" $suite
    done
}

echo "🧪 AutoBot Comprehensive Test Suite"
echo "===================================="
echo "📁 Results directory: $RESULT_DIR"
echo ""

banner "Phase 1: Unit Tests"
run_phase unit "${UNIT_SUITES[@]}"
banner "Phase 2: Integration Tests"
run_phase integration "${INTEGRATION_SUITES[@]}"
banner "Phase 3: Performance Tests"
run_phase performance "${PERFORMANCE_SUITES[@]}"
banner "Phase 4: SLM Backend and NPU Worker"
run_phase component "${COMPONENT_SUITES[@]}"

banner "Phase 5: Service Auth Verification"
python3 "$SERVICE_AUTH_VERIFIER" > "$RESULT_DIR/service_auth_verification.txt" 2>&1 || FAILED=$((FAILED + 1))
cat "$RESULT_DIR/service_auth_verification.txt"
echo ""

DURATION=$(($(date +%s) - START_TIME))
banner "Test Results Summary"
echo "Total Duration: ${DURATION}s"
echo "Results Directory: $RESULT_DIR"
echo ""

if [ "$FAILED" -eq 0 ]; then
    echo "✅ All test suites PASSED"
    exit 0
fi
echo "❌ $FAILED test suite(s) FAILED; review the JUnit XML in $RESULT_DIR and the output above"
exit 1
