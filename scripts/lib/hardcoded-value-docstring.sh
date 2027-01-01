#!/usr/bin/env bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Docstring citations for the model and URL rules (#17183). Sourced by
# hardcoded-value-rules.sh, which is held under its shell size ceiling.
#
# A line counts only when it lies wholly inside a module, class or function
# docstring: code sharing its first or last line keeps the line reported. Any
# doubt (no file, not Python, does not parse, no python3) reports the finding.

# Prints the line numbers that belong wholly to a docstring.
_HV_DOCSTRING_PY='
import ast, sys

with open(sys.argv[1], "rb") as handle:
    source = handle.read()
lines = source.splitlines()
owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
for node in ast.walk(ast.parse(source)):
    if not isinstance(node, owners) or ast.get_docstring(node, clean=False) is None:
        continue
    doc = node.body[0]
    before = lines[doc.lineno - 1][: doc.col_offset].strip()
    after = lines[doc.end_lineno - 1][doc.end_col_offset :].strip()
    first = doc.lineno + bool(before)
    last = doc.end_lineno - bool(after and not after.startswith(b"#"))
    print(*range(first, last + 1))
'

# One parse per file, and only for a file that is about to report.
declare -A _HV_DOCSTRING_LINES=()

# 0 when line $2 of file $1 is docstring text.
_hv_in_docstring() {
    local file="$1" found
    [[ $file == *.py && -f $file ]] || return 1
    if [ -z "${_HV_DOCSTRING_LINES[$file]+set}" ]; then
        # A failed parse leaves the list empty, so the finding is reported.
        found="$(python3 -I -c "$_HV_DOCSTRING_PY" "$file" 2>/dev/null)" || found=""
        _HV_DOCSTRING_LINES[$file]=" ${found//$'\n'/ } "
    fi
    [[ ${_HV_DOCSTRING_LINES[$file]} == *" $2 "* ]]
}
