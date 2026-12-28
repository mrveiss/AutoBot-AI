#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Detect hardcoded values that should use SSOT config — TREE SCAN entry point.
# Used by: .github/workflows/ssot-coverage.yml
# Reference: docs/developer/HARDCODING_PREVENTION.md
#
# #14371: this is now a thin entry point. Every rule lives in
# scripts/lib/hardcoded-value-rules.sh, which carries the UNION of what the
# three former detectors implemented — this one, the dormant
# autobot-infrastructure/shared/scripts/detect-hardcoded-values.sh, and the
# pre-commit hook. The hook is the other entry point onto the same rules.
#
# This one differs from the hook in exactly two ways, and both are entry-point
# policy rather than rule content:
#   * it scans a tree rather than the staged file list;
#   * it always exits 0 on a completed scan, pass or fail. The verdict travels
#     in the `status` field, which ssot-coverage.yml enforces as-is (#14914);
#     a non-zero exit from here therefore means the scan did NOT complete, and
#     that workflow treats it as a failure rather than as a clean result.
#     Keep those two facts together: making this script exit 1 on violations
#     would make a real verdict indistinguishable from a crashed run.
#
# Usage: detect-hardcoded-values.sh [--json|--report|--audit-baseline|--prune-baseline|--help]
#                                   [--paths-from=FILE]

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib/hardcoded-value-rules.sh
source "${REPO_ROOT}/scripts/lib/hardcoded-value-rules.sh" || {
    echo "FATAL: cannot load scripts/lib/hardcoded-value-rules.sh — refusing to report clean" >&2
    exit 1
}
# shellcheck source=scripts/lib/hardcoded-value-prune.sh
source "${REPO_ROOT}/scripts/lib/hardcoded-value-prune.sh" || {
    echo "FATAL: cannot load scripts/lib/hardcoded-value-prune.sh — refusing to prune" >&2
    exit 1
}

BASELINE="${REPO_ROOT}/pipeline-scripts/hardcoded_values_baseline.txt"

OUTPUT_FORMAT="text"
REPORT_MODE=false
AUDIT_BASELINE=false
PRUNE_BASELINE=false
PATHS_FROM=""

for arg in "$@"; do
    case "$arg" in
        --json)            OUTPUT_FORMAT="json" ;;
        --report)          REPORT_MODE=true ;;
        --audit-baseline)  AUDIT_BASELINE=true ;;
        --prune-baseline)  PRUNE_BASELINE=true ;;
        --paths-from=*)    PATHS_FROM="${arg#--paths-from=}" ;;
        --help)
            echo "Usage: $0 [--json|--report|--audit-baseline|--prune-baseline|--help]"
            echo "  --json            Output results as JSON"
            echo "  --report          Show the detailed violation report"
            echo "  --audit-baseline  Fail on baseline entries that claim more findings than the scan finds"
            echo "                    (matched 0: delete the entry; matched fewer: lower its count)"
            echo "  --prune-baseline  Rewrite the baseline to what is actually found (REMOVES only)"
            echo "  --paths-from=FILE With --audit-baseline: scan only the repo paths listed in FILE and"
            echo "                    audit only their entries (the pre-push audit, #18808)"
            exit 0
            ;;
    esac
done

# Directories to scan: HV_SCAN_DIRS, from scripts/lib/hardcoded-value-rules.sh.
# #17329: this list used to live here, which is why the pre-commit hook -- the
# other caller of the same rule set -- did not apply it and blocked commits on
# files this scan never visits. A scope two entry points must agree on belongs
# with the rules they share, not inside one of them.
SCAN_DIRS=("${HV_SCAN_DIRS[@]}")

# Every scan directory must exist before anything is scanned (#14912 review).
#
# hv_scan_tree treats a missing directory as a silent no-op (`[ -d "$root" ] ||
# return 0`), so one moved or renamed entry in SCAN_DIRS yields nothing while
# the other five still yield hundreds. Reproduced: with autobot-slm-backend
# absent, a prune run dropped every baseline key under it, exited 0, and printed
# the same success line a legitimate one-entry cleanup prints — and the audit
# then passed, because every surviving entry still matched. The empty-scan
# refusal below never fired, because the scan was not empty.
#
# Checked here rather than only in the prune branch, because a partial scan
# corrupts EVERY mode: --json under-reports the violation counts that
# ssot-coverage.yml decides pass/fail from, and --audit-baseline reports the
# unreached directory's entries as STALE, which is a false accusation that
# sends an author to prune away real records.
for dir in "${SCAN_DIRS[@]}"; do
    [ -d "$REPO_ROOT/$dir" ] && continue
    echo "FATAL: scan directory '${dir}' does not exist under ${REPO_ROOT}." >&2
    echo "  Refusing to scan a partial tree: findings under it would be missing," >&2
    echo "  its baseline entries would look stale, and a prune would delete them." >&2
    echo "  If the layout changed on purpose, update SCAN_DIRS in this script." >&2
    exit 1
done

hv_load_baseline "$BASELINE" || exit 1

# #18808: a scoped audit, for pre-push. Only --audit-baseline may scope -- a scoped --json would
# under-report the verdict and a scoped prune would delete every entry outside the scope.
declare -A HV_ONLY_FILES=()
if [ -n "$PATHS_FROM" ]; then
    if [ "$AUDIT_BASELINE" != true ] || [ ! -r "$PATHS_FROM" ]; then
        echo "FATAL: --paths-from needs --audit-baseline and a readable file" >&2
        exit 1
    fi
    while IFS= read -r path; do
        [ -n "$path" ] && HV_ONLY_FILES["$path"]=1
    done < "$PATHS_FROM"
    SCAN_DIRS=()
    for path in "${!HV_ONLY_FILES[@]}"; do
        hv_path_in_scan_dirs "$path" && SCAN_DIRS+=("$path")
    done
fi

# Where an already-baselined occurrence of this value may have come from (#15196).
#
# The baseline is keyed by path, so code MOVED out of a baselined file reads as a
# brand-new violation in its new home and a stranded entry in the old one. Both
# halves are true to the detector and neither tells the maintainer the value is
# years old. This names the file whose entry for the same class and value now
# claims more than the scan found, i.e. the likely origin of a relocated value.
# Prints nothing when there is none: a new value is then genuinely new. It only
# annotates; it never suppresses, so it cannot be used to wave a finding through.
# Needs a completed hv_partition (HV_BASELINE_SEEN is read).
hv_relocation_note() {
    local class="${1:?class required}" file="${2:?file required}" value="${3-}" key old
    for key in "${HV_SORTED_KEYS[@]}"; do
        [[ $key == "${class}|"*"|${value}" ]] || continue
        old="${key#"${class}|"}"
        old="${old%"|${value}"}"
        [ "$old" != "$file" ] || continue
        # A scoped audit (--paths-from) only scanned its own paths: an unscanned file's entry
        # looks stranded but is simply unread, so it is no evidence of a move.
        if [ "${#HV_ONLY_FILES[@]}" -gt 0 ] && [ -z "${HV_ONLY_FILES[$old]:-}" ]; then continue; fi
        [ "${HV_BASELINE_SEEN[$key]:-0}" -lt "${HV_BASELINE[$key]}" ] || continue
        printf ' (relocated? the baseline records this value under %s, which no longer has it: the value is old, not new; replace it with the SSOT constant rather than re-baselining it)' "$old"
        return 0
    done
    return 0
}

RAW=$(mktemp); NEWFILE=$(mktemp)
trap 'rm -f "$RAW" "$NEWFILE"' EXIT
(
    cd "$REPO_ROOT" || exit 1
    for dir in "${SCAN_DIRS[@]}"; do hv_scan_tree "$dir"; done
) > "$RAW"

# Redirection, not a pipe: through a pipe hv_partition runs in a subshell and
# its counters die with it — see the note on the function.
hv_partition < "$RAW" > "$NEWFILE"
SUPPRESSED="$HV_SUPPRESSED"
# Sorted once, here, because hv_relocation_note runs in a subshell per finding and cannot cache.
mapfile -t HV_SORTED_KEYS < <(printf '%s\n' "${!HV_BASELINE[@]}" | LC_ALL=C sort)
NEW=$(cat "$NEWFILE")

count_of() { grep -c "$1" "$NEWFILE" || true; }
TOTAL_VIOLATIONS=$(count_of '^VIOLATION|')
SSOT_VIOLATIONS=$(count_of '^VIOLATION|ssot|')
OTHER_VIOLATIONS=$(count_of '^VIOLATION|other|')
WARNINGS=$(count_of '^WARNING|')

# The verdict, and the ONE place that decides it (#14914).
#
# This used to read `[ "$SSOT_VIOLATIONS" -gt 0 ]`, which meant the eight
# `other`-class rules — AutoBot paths, DB DSNs, URLs, account identities, roles,
# categories, timeouts, magic numbers — were detected, counted, written into the
# JSON, printed to the report, and gated on by nothing. Two thirds of the merged
# rule set was surface with no sink. The merged base carried nine `other`
# findings under a green `SSOT Configuration Compliance` while that was true.
#
# The enforcement axis is SEVERITY, not class:
#
#   VIOLATION  blocks. Both classes. `ssot` and `other` differ in what the fix
#              LOOKS like — an `ssot` finding names the exact config key that
#              replaces it, an `other` one names the family — not in whether the
#              value belongs in the source. A hardcoded DSN is not less wrong
#              for having no `config.vm.*` entry to point at.
#   WARNING    is advisory and deliberately does not block. There is exactly one
#              (`offset=0`, _hv_rule_magic_number), and that carve-out predates
#              this change: detector 3 chose it because the shape is common
#              enough to be noise. WARNINGS are counted separately and are not
#              part of TOTAL_VIOLATIONS, so the intent is expressed by the
#              severity a rule emits, in the rule, rather than by which counter
#              this line happens to read.
#
# Adding an advisory rule therefore means emitting WARNING from it. It does not
# mean parking a class outside the gate, because that is indistinguishable from
# the bug above.
STATUS="pass"
[ "$TOTAL_VIOLATIONS" -gt 0 ] && STATUS="fail"

if [ "$AUDIT_BASELINE" = true ]; then
    # #19312 review: a scoped (pre-push) audit also gives the verdict for its paths. An entry
    # over-claiming is one way a changed file drifts from the baseline; a NEW value in it is
    # the other, and the pre-push check that saw only the first passed the second.
    if [ "${#HV_ONLY_FILES[@]}" -gt 0 ] && [ "$TOTAL_VIOLATIONS" -gt 0 ]; then
        echo "${TOTAL_VIOLATIONS} hardcoded value(s) in the changed files are not in ${BASELINE#"$REPO_ROOT"/}:"
        grep '^VIOLATION|' "$NEWFILE" | while IFS='|' read -r sev class file lineno value; do
            echo "  ${sev}|${class}|${file}|${lineno}|${value}$(hv_relocation_note "$class" "$file" "$value")"
        done
        echo
        echo "Move each value to the SSOT config (see the detector's --report for the fix per class)."
        exit 1
    fi
    # `claimed|found|key` per entry that found fewer than it claims (#16334).
    # found 0 -> delete the entry; 0 < found < claimed -> lower it to found.
    # Calling both "no longer match anything" made #16298 delete an entry that
    # still covered a live finding, so the two are listed and worded apart.
    SHORT=$(hv_stale_baseline_entries | LC_ALL=C sort -t'|' -k3)
    if [ "${#HV_ONLY_FILES[@]}" -gt 0 ]; then
        # A scoped audit (--paths-from): an entry for a file it did not scan is not stale.
        SHORT=$(while IFS='|' read -r claimed found class file rest; do
            [ -n "${HV_ONLY_FILES[$file]:-}" ] && printf '%s|%s|%s|%s|%s\n' "$claimed" "$found" "$class" "$file" "$rest"
        done <<< "$SHORT"; true)
    fi
    if [ -n "$SHORT" ]; then
        UNMATCHED=(); OVERCOUNTED=()
        while IFS='|' read -r claimed found key; do
            [ -n "$key" ] || continue
            if [ "$found" -eq 0 ]; then
                UNMATCHED+=("  STALE  ${key}  (matched 0 of ${claimed}: delete this entry)")
            else
                OVERCOUNTED+=("  OVER   ${key}  (matched ${found} of ${claimed}: lower it to ${found}, do not delete)")
            fi
        done <<< "$SHORT"
        echo "$(( ${#UNMATCHED[@]} + ${#OVERCOUNTED[@]} )) baseline entr(ies) in ${BASELINE#"$REPO_ROOT"/} claim more findings than the scan found:"
        if [ "${#UNMATCHED[@]}" -gt 0 ]; then
            echo
            echo "${#UNMATCHED[@]} match nothing any more:"
            printf '%s\n' "${UNMATCHED[@]}"
        fi
        if [ "${#OVERCOUNTED[@]}" -gt 0 ]; then
            echo
            echo "${#OVERCOUNTED[@]} still match, but fewer times than they claim:"
            printf '%s\n' "${OVERCOUNTED[@]}"
        fi
        echo
        # #14912: this used to stop at "here is what is wrong". Most of the cost
        # of this check was never the rule, it was that the person who hit it --
        # usually the person who just FIXED a hardcoded value -- was not told how
        # to recover, and the file to edit has nothing to do with their change.
        echo "You almost certainly just fixed or moved these. Recover with one command:"
        echo
        echo "    ./pipeline-scripts/detect-hardcoded-values.sh --prune-baseline"
        echo
        echo "then commit the changed baseline. Prune deletes the entries that match"
        echo "nothing and lowers the others to what was found. It only ever REMOVES or"
        echo "LOWERS — it cannot add a key or raise a count — so it cannot be used to"
        echo "silence a new finding. That direction is blocked independently by"
        echo "pipeline-scripts/check_baseline_no_growth.sh."
        echo
        echo "Why this blocks rather than warns: an entry naming a path that has moved"
        echo "exempts nothing today, but silently re-permits the value the moment that"
        echo "path comes back; an entry claiming more than it finds leaves room for a"
        echo "new occurrence of the same value in that file to slip in unreported."
        exit 1
    fi
    echo "hardcoded-values: every baseline entry matches as many findings as it claims"
    exit 0
fi

if [ "$PRUNE_BASELINE" = true ]; then
    # Refuse to write the result of a scan that found nothing. An empty result
    # and a broken detector are indistinguishable here, and this path REWRITES
    # the record; the no-growth guard will not object either, because shrinking
    # is allowed by design.
    #
    # The PARTIAL-scan case -- far more dangerous, because the total stays
    # non-zero and this check never fires -- is handled by the SCAN_DIRS
    # existence assertion near the top, not here.
    #
    # No proportional-loss guard, deliberately: a percentage threshold has no
    # non-arbitrary value, and it would block the one legitimate large prune
    # (a genuine sweep that fixes many violations at once) while still passing
    # any loss that happened to fall under it. The existence check removes the
    # cause rather than rationing the symptom.
    TOTAL_FOUND=$(grep -c . "$RAW" || true)
    if [ "$TOTAL_FOUND" -eq 0 ]; then
        echo "FATAL: the scan found 0 findings, so pruning would empty the baseline." >&2
        echo "  A tree carrying ${#HV_BASELINE[@]} baselined findings does not legitimately" >&2
        echo "  drop to zero. This looks like a broken scan, not a fixed repository —" >&2
        echo "  refusing to rewrite the baseline from it." >&2
        exit 1
    fi
    PRUNED=$(mktemp)
    trap 'rm -f "$RAW" "$NEWFILE" "$PRUNED" "${BASELINE}.tmp"' EXIT
    # Line-preserving rewrite (#18054): comments, recorded reasons and entry
    # order are copied through; only a stale entry (and the comment run directly
    # above it) is dropped, and a lowered entry gets its new count in place.
    # See hv_rewrite_baseline_pruned for the ownership rule.
    hv_pruned_baseline > "$PRUNED"
    KEPT=$(grep -c . "$PRUNED" || true)
    BEFORE=${#HV_BASELINE[@]}
    hv_rewrite_baseline_pruned "$BASELINE" "$PRUNED" > "${BASELINE}.tmp"
    # The leading comment block carries the rules governing this file --
    # including "this file only ever shrinks" -- and a file without one is not
    # written.
    HEADER_LINES=$(awk '/^#/ { c++; next } { exit } END { print c + 0 }' "${BASELINE}.tmp")
    if [ "$HEADER_LINES" -eq 0 ]; then
        rm -f "${BASELINE}.tmp"
        echo "FATAL: refusing to write a baseline with no header — the rules governing" >&2
        echo "  this file live in it." >&2
        exit 1
    fi
    mv "${BASELINE}.tmp" "$BASELINE"
    echo "hardcoded-values: baseline pruned — ${BEFORE} key(s) -> ${KEPT} key(s), $((BEFORE - KEPT)) removed"
    echo "  Removal-only: no key was added and no count raised (hv_pruned_baseline"
    echo "  iterates existing keys and emits min(baseline, found)). Comments and entry"
    echo "  order are untouched; only a stale entry's own comment run was removed with it."
    echo "  Review the diff and commit it with the change that fixed the violations."
    exit 0
fi

if [ "$OUTPUT_FORMAT" = "json" ]; then
    cat <<ENDJSON
{
  "status": "$STATUS",
  "total_violations": $TOTAL_VIOLATIONS,
  "ssot_violations": $SSOT_VIOLATIONS,
  "other_violations": $OTHER_VIOLATIONS,
  "warnings": $WARNINGS,
  "baselined": $SUPPRESSED
}
ENDJSON
elif [ "$REPORT_MODE" = true ]; then
    echo "========================================"
    echo " SSOT Hardcoded Value Detection Report"
    echo "========================================"
    echo
    echo "Rules applied:    ${#HV_RULES[@]} (${HV_RULES[*]})"
    echo "Status:           $STATUS"
    echo "New violations:   $TOTAL_VIOLATIONS (ssot=$SSOT_VIOLATIONS, other=$OTHER_VIOLATIONS)"
    echo "New warnings:     $WARNINGS"
    # Printed on every run, pass or fail: a backlog nobody is reminded of is
    # indistinguishable from no backlog.
    echo "Known backlog:    $SUPPRESSED finding(s) baselined, tracked in $HV_BASELINE_ISSUE"
    echo
    if [ -n "$NEW" ]; then
        echo "--- New findings ---"
        printf '%s\n' "$NEW" | while IFS='|' read -r sev class file lineno value; do
            [ -n "$sev" ] && echo "[$sev/$class] $file:$lineno  $value$(hv_relocation_note "$class" "$file" "$value")"
        done
    fi
else
    echo "SSOT Coverage: $STATUS (new=$TOTAL_VIOLATIONS, ssot=$SSOT_VIOLATIONS, other=$OTHER_VIOLATIONS, baselined=$SUPPRESSED, rules=${#HV_RULES[@]})"
fi

exit 0
