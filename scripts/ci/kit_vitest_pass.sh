#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# One pass of the shared UI kit vitest suite (#22026), run from libs/autobot-ui.
#
#   kit_vitest_pass.sh ordered   the suite in its normal file order
#   kit_vitest_pass.sh <seed>    the suite shuffled with that fixed seed (replay: same seed, same order)
#
# Each pass writes per-test durations to test-results/kit-<label>.json and prints the slowest tests,
# so a test running near the per-test timeout is visible as such. A failing pass fails the step.
set -euo pipefail

label="${1:?usage: kit_vitest_pass.sh ordered|<seed>}"
slowest="${KIT_SLOWEST_SHOWN:-10}"
out="test-results/kit-${label}.json"
mkdir -p test-results

order_args=()
if [ "$label" != "ordered" ]; then
  order_args=(--sequence.shuffle --sequence.seed="$label")
fi

echo "::group::kit vitest pass: ${label}"
echo "kit vitest pass ${label}${order_args:+ (shuffle seed ${label})}"
status=0
npx vitest run ${order_args[@]+"${order_args[@]}"} --reporter=default --reporter=json --outputFile.json="$out" || status=$?
echo "::endgroup::"

if [ -s "$out" ]; then
  echo "slowest ${slowest} tests, pass ${label}:"
  node -e '
    const r = JSON.parse(require("fs").readFileSync(process.argv[1], "utf8"));
    const rows = r.testResults.flatMap((f) => f.assertionResults.map((a) => [a.duration || 0, a.fullName]));
    rows.sort((x, y) => y[0] - x[0]).slice(0, Number(process.argv[2])).forEach(([ms, name]) => {
      console.log(`${String(Math.round(ms)).padStart(7)} ms  ${name}`);
    });
  ' "$out" "$slowest" || echo "::warning::duration summary unavailable for pass ${label}"
fi

if [ "$status" -ne 0 ]; then
  echo "::error::kit vitest pass ${label} failed; replay locally with the same seed"
fi
exit "$status"
