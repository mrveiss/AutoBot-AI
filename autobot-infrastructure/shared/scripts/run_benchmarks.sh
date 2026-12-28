#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# Performance Benchmark Runner
# Issue #58 - Performance Benchmarking Suite
# Author: mrveiss

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Configuration. The suites are backend tests and run from the repository root, where pytest.ini is (#21680).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/lib/git-root.sh
source "${SCRIPT_DIR}/../../../scripts/lib/git-root.sh" || {
    echo "FATAL: cannot load scripts/lib/git-root.sh" >&2
    exit 1
}
REPO_ROOT="$(git_repo_root "$SCRIPT_DIR")" || {
    echo "FATAL: ${SCRIPT_DIR} is not in a git checkout" >&2
    exit 1
}
API_SUITE="autobot-backend/api/api_endpoints_performance_test.py"
RAG_SUITE="autobot-backend/knowledge/rag_queries_performance_test.py"
RAG_PRECISION="autobot-backend/knowledge/rag_retrieval_precision_test.py"
RESULTS_DIR="$REPO_ROOT/reports/benchmarks"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
RESULTS_FILE="$RESULTS_DIR/benchmark_results_${TIMESTAMP}.json"

echo -e "${BLUE}=== AutoBot Performance Benchmarking Suite ===${NC}"
echo -e "Timestamp: $(date)"
echo -e "Repository: ${REPO_ROOT}"
echo ""

# Parse arguments
CATEGORY="all"
PYTEST_ARGS=(--tb=short)
SAVE_RESULTS=true
COMPARE_BASELINE=false

while [[ $# -gt 0 ]]; do
    case $1 in
        --api)
            CATEGORY="api"
            shift
            ;;
        --rag)
            CATEGORY="rag"
            shift
            ;;
        --all)
            CATEGORY="all"
            shift
            ;;
        -v|--verbose)
            # `-s` too: the suites print each measurement in work units.
            PYTEST_ARGS+=(-v -s)
            shift
            ;;
        --no-save)
            SAVE_RESULTS=false
            shift
            ;;
        --compare)
            COMPARE_BASELINE=true
            shift
            ;;
        -h|--help)
            echo "Usage: $0 [OPTIONS]"
            echo ""
            echo "Options:"
            echo "  --api          Run only API benchmarks"
            echo "  --rag          Run only RAG benchmarks"
            echo "  --all          Run all benchmarks (default)"
            echo "  -v, --verbose  Verbose output"
            echo "  --no-save      Don't save results to file"
            echo "  --compare      Compare against baseline"
            echo "  -h, --help     Show this help"
            exit 0
            ;;
        *)
            echo -e "${RED}Unknown option: $1${NC}"
            exit 1
            ;;
    esac
done

cd "$REPO_ROOT"

# Activate virtual environment if exists
if [ -f "venv/bin/activate" ]; then
    echo -e "${YELLOW}Activating virtual environment...${NC}"
    # shellcheck source=/dev/null
    source venv/bin/activate
fi

# Verify dependencies
echo -e "${BLUE}Checking dependencies...${NC}"
python -c "import pytest; import numpy" 2>/dev/null || {
    echo -e "${RED}Missing dependencies. Install with: pip install pytest numpy${NC}"
    exit 1
}

if [ "$SAVE_RESULTS" = true ]; then
    mkdir -p "$RESULTS_DIR"
    # (#14876) pytest-json-report is what produces the machine-readable
    # benchmark report; it is declared in
    # autobot-infrastructure/shared/scripts/requirements.txt. Its stderr is
    # kept, so a broken install does not read as an absent one, and a run that
    # cannot record its results says so before it measures anything.
    if ! python -c "import pytest_json_report"; then
        echo -e "${RED}pytest-json-report is not installed, so NO benchmark report can be produced.${NC}" >&2
        echo -e "${RED}Install it with: pip install -r autobot-infrastructure/shared/scripts/requirements.txt${NC}" >&2
        echo -e "${RED}or run with --no-save to measure without a report.${NC}" >&2
        exit 1
    fi
    PYTEST_ARGS+=(--json-report "--json-report-file=$RESULTS_FILE")
fi

echo -e "${GREEN}Dependencies OK${NC}"
echo ""

# Run benchmarks based on category
echo -e "${BLUE}Running benchmarks (Category: ${CATEGORY})...${NC}"
echo ""

case $CATEGORY in
    api) SUITES=("$API_SUITE") ;;
    rag) SUITES=("$RAG_SUITE" "$RAG_PRECISION") ;;
    all) SUITES=("$API_SUITE" "$RAG_SUITE" "$RAG_PRECISION") ;;
esac

BENCHMARK_EXIT_CODE=0
python -m pytest "${SUITES[@]}" "${PYTEST_ARGS[@]}" || BENCHMARK_EXIT_CODE=$?

echo ""

if [ "$SAVE_RESULTS" = true ]; then
    if [ ! -s "$RESULTS_FILE" ]; then
        echo -e "${RED}Benchmark report generation FAILED - ${RESULTS_FILE} is absent or empty${NC}" >&2
        # Pytest's own code says why, e.g. 4 for a usage error; a green run without a report is still a failure.
        [ "$BENCHMARK_EXIT_CODE" -ne 0 ] || BENCHMARK_EXIT_CODE=1
        exit "$BENCHMARK_EXIT_CODE"
    fi
    echo -e "${GREEN}Results saved to: ${RESULTS_FILE}${NC}"
fi

# Compare against baseline if requested
if [ "$COMPARE_BASELINE" = true ]; then
    BASELINE_FILE="$RESULTS_DIR/baseline.json"
    if [ -f "$BASELINE_FILE" ]; then
        echo -e "${BLUE}Comparing against baseline...${NC}"
        echo -e "${YELLOW}Baseline comparison not yet implemented${NC}"
    else
        echo -e "${YELLOW}No baseline file found at: ${BASELINE_FILE}${NC}"
        echo "A baseline is a file written by BenchmarkRunner.save_results, not the pytest report of this script."
    fi
fi

echo ""

# Summary
if [ $BENCHMARK_EXIT_CODE -eq 0 ]; then
    echo -e "${GREEN}=== Benchmarking Complete (PASSED) ===${NC}"
else
    echo -e "${RED}=== Benchmarking Complete (SOME FAILURES) ===${NC}"
fi

echo -e "Results: ${RESULTS_DIR}/"
echo -e "Run with -v for detailed output"
echo ""

# Quick performance summary
echo -e "${BLUE}Quick Performance Summary:${NC}"
echo "  - Run API benchmarks: $0 --api"
echo "  - Run RAG benchmarks: $0 --rag"
echo "  - Run all benchmarks: $0 --all"
echo "  - Verbose mode: $0 --all -v"
echo ""

exit $BENCHMARK_EXIT_CODE
