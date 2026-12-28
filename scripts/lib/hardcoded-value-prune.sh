#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Baseline prune for the hardcoded-value gate (#18054). Split out of
# scripts/lib/hardcoded-value-rules.sh, which is a grandfathered file held under
# its shell size ceiling: the rule set scans, this file only rewrites the
# baseline from a completed scan. Sourced by pipeline-scripts/detect-hardcoded-values.sh
# AFTER the rules library, whose hv_partition fills HV_BASELINE / HV_BASELINE_SEEN.

# The baseline rewritten to what the last scan actually found -- REMOVAL ONLY.
#
# WHY THIS IS SAFE, structurally rather than by inspection. Two properties, and
# both come from the shape of the loop rather than from a check that could be
# forgotten:
#
#   * it iterates "${!HV_BASELINE[@]}" -- keys ALREADY in the baseline -- so it
#     cannot introduce one. Findings are never iterated here.
#   * it emits min(baseline_count, seen_count), so it cannot raise one.
#
# That matters because a prune that could add or increment would BE the bypass
# check_baseline_no_growth.sh exists to prevent: fix nothing, run prune, and
# every new finding becomes "known". The two guards are complementary only
# while this direction is closed by construction.
#
# hv_partition increments HV_BASELINE_SEEN BEFORE testing it against the
# allowance, so `seen` is the true number of findings for that key, including
# any beyond what the baseline permits. That is what makes min() correct: a key
# baselined at 2 and now found 3 times prunes to 2, not 3.
#
# Requires a completed hv_partition over a FULL tree scan. Pruning against a
# partial scan drops every key the scan did not reach.
#
# The live risk is a scan DIRECTORY that has moved or been renamed, because
# hv_scan_tree treats a missing root as a silent no-op: the other directories
# still produce hundreds of findings, so the total stays non-zero and an
# empty-scan check cannot see it. Reproduced during review -- one absent
# directory silently removed every baseline key beneath it, exit 0.
#
# An earlier version of this comment also cited "a rules file that failed to
# load". That path was never reachable: detect-hardcoded-values.sh fails fatally
# on an unsourceable library before any scanning begins. Naming a risk the code
# already forecloses makes the remaining, real one look handled -- so the
# caller now asserts every SCAN_DIRS entry exists before it scans.
hv_pruned_baseline() {
    local key kept seen
    for key in "${!HV_BASELINE[@]}"; do
        kept="${HV_BASELINE[$key]}"
        seen="${HV_BASELINE_SEEN[$key]:-0}"
        [ "$seen" -lt "$kept" ] && kept="$seen"
        [ "$kept" -gt 0 ] && printf '%s|%s\n' "$kept" "$key"
    done
    return 0
}

# Rewrite BASELINE ($1) to stdout, applying the surviving counts in KEPT ($2,
# `<count>|<key>` lines, as hv_pruned_baseline prints them). #18054.
#
# LINE-PRESERVING, not regenerated: the old prune rebuilt the body from the keys
# alone, so every comment between entries -- including recorded `# reviewed:`
# reasons -- vanished and the entries were re-sorted. Here every line is copied
# in its original order; only an entry line is ever touched, and only by
# lowering its count or dropping it. Nothing the prune did not decide about can
# be lost, and a second run over its own output changes nothing.
#
# COMMENT OWNERSHIP follows the format's own convention (see the baseline
# header): a justification is the contiguous run of `#` lines DIRECTLY above
# its entry, no blank line between. That run belongs to the entry and goes with
# it when the entry is dropped. Kept always: the leading block before the first
# entry (the header, even where it touches the first entry), blank-separated
# comment blocks, and any trailing comments.
hv_rewrite_baseline_pruned() {
    awk -v kfile="${2:?kept-counts file required}" '
        function flush(  i) { for (i = 1; i <= n; i++) print buf[i]; n = 0 }
        FILENAME == kfile { c = index($0, "|"); kept[substr($0, c + 1)] = substr($0, 1, c - 1); next }
        /^[[:space:]]*(#|$)/ { if (seen) buf[++n] = $0; else print; next }
        {
            seen = 1
            key = substr($0, index($0, "|") + 1)
            if (key in kept) { flush(); print kept[key] "|" key; next }
            own = n
            while (own > 0 && buf[own] ~ /^[[:space:]]*#/) own--
            for (i = 1; i <= own; i++) print buf[i]
            n = 0
        }
        END { flush() }
    ' "$2" "${1:?baseline path required}"
}
