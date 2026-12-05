# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# POSIX sh, sourced (never executed). THE shell validator and reader of locale-inputs.txt (#22744): used by
# gen-locales.sh and, through scripts/lib/slm_locale_inputs.sh, by the shell syncs. The Python reader
# (services/slm_locale_inputs.py) applies the same rules and a test pins both to one case table.

# locale_input_valid <entry>: succeeds for a repo-relative path. Rejects an empty entry, an absolute path, a leading
# '-' (would read as an option), and any '.' or '..' segment.
locale_input_valid() {
    case "$1" in
        '' | /* | -* | . | .. | ./* | ../* | */. | */.. | */./* | */../*) return 1 ;;
    esac
    return 0
}

# locale_inputs_list <declaration-file>: prints each declared entry (comments and blank lines skipped, whitespace
# trimmed), one per line; names the offending entry on stderr and fails when one is invalid.
locale_inputs_list() {
    sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^#/d' -e '/^$/d' "$1" |
        while IFS= read -r entry; do
            locale_input_valid "$entry" || {
                echo "locale-inputs: invalid entry '$entry' in $1" >&2
                exit 1
            }
            printf '%s\n' "$entry"
        done
}
