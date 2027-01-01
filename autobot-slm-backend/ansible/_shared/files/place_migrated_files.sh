#!/bin/sh
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
# AutoBot - AI-Powered Automation Platform
# Author: mrveiss
#
# Move migrated files from the folder they arrived in into their target, on the target's host (#24401).
#
#   place_migrated_files.sh --from=DIR --to=DIR --owner=USER --group=GROUP --replace=yes|no --stamp=TEXT
#
# A file that is already at the target is left alone and named. With --replace=yes it is replaced, and the old one
# stays beside it as <name>.before-migration-<stamp>; an env file is never replaced. Only what this run puts there,
# files and new folders, changes its owner. What was not moved stays in --from.
set -eu

die() {
    echo "failed: $*"
    exit 1
}

from="" to="" owner="" group="" replace=no stamp=""
for argument in "$@"; do
    case $argument in
        --from=*) from=${argument#--from=} ;;
        --to=*) to=${argument#--to=} ;;
        --owner=*) owner=${argument#--owner=} ;;
        --group=*) group=${argument#--group=} ;;
        --replace=*) replace=${argument#--replace=} ;;
        --stamp=*) stamp=${argument#--stamp=} ;;
        *) die "unknown option $argument" ;;
    esac
done
[ -n "$to" ] && [ -n "$owner" ] && [ -n "$group" ] && [ -n "$stamp" ] || die "--to, --owner, --group and --stamp are needed"
[ -d "$from" ] || die "nothing arrived in $from"

make_dir() {
    [ ! -d "$1" ] || return 0
    make_dir "$(dirname "$1")"
    mkdir "$1"
    chown "$owner:$group" "$1"
}

is_env_file() {
    case ${1##*/} in
        .env* | env.* | *.env) return 0 ;;
    esac
    return 1
}

place() {
    relative=${1#"$from"/}
    target=$to/$relative
    if [ -L "$1" ]; then
        echo "not moved, it is a link: $relative"
        return 0
    fi
    if [ -e "$target" ] || [ -L "$target" ]; then
        if [ "$replace" != yes ] || [ -d "$target" ] || is_env_file "$relative"; then
            echo "left as it was: $target"
            return 0
        fi
        old=$target.before-migration-$stamp
        [ ! -e "$old" ] || die "$old exists; it is not replaced"
        mv "$target" "$old"
        echo "replaced, the old one is $old"
    fi
    make_dir "$(dirname "$target")"
    mv "$1" "$target"
    chown "$owner:$group" "$target"
    chmod o-w "$target"
    moved=$((moved + 1))
}

make_dir "$to"
find "$from" ! -type d | {
    moved=0
    while IFS= read -r file; do
        place "$file"
    done
    echo "moved $moved files to $to"
}
find "$from" -type d -empty -delete
[ ! -d "$from" ] || echo "what was not moved is in $from"
