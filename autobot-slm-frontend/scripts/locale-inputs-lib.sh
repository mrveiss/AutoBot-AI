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
# trimmed), one per line; names the problem on stderr and fails when the file is unreadable or an entry is invalid.
locale_inputs_list() {
    [ -r "$1" ] || { echo "locale-inputs: cannot read the declaration $1" >&2; return 1; }
    _lil_body="$(sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^#/d' -e '/^$/d' "$1")" ||
        { echo "locale-inputs: could not read $1" >&2; return 1; }
    [ -n "$_lil_body" ] || return 0
    while IFS= read -r _lil_entry; do
        locale_input_valid "$_lil_entry" || {
            echo "locale-inputs: invalid entry '$_lil_entry' in $1" >&2
            return 1
        }
        printf '%s\n' "$_lil_entry"
    done <<EOF_LIL
$_lil_body
EOF_LIL
}
