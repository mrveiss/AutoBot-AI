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
#
# A database and its -wal, -shm and -journal files are one group: one of them at the target occupies all, and they
# are moved or left together. The old ones are set aside as <name>.before-migration-<stamp>-wal and so on, which
# keeps the copy readable as a database.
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
newline='
'
sidecars="-wal -shm -journal"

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

exists() {
    [ -e "$1" ] || [ -L "$1" ]
}

# A folder the file needs is something else at the target.
in_the_way() {
    parent=${1%/*}
    while [ "$parent" != "$to" ] && [ "$parent" != "${parent%/*}" ]; do
        if exists "$parent" && [ ! -d "$parent" ]; then
            return 0
        fi
        parent=${parent%/*}
    done
    return 1
}

# The database, or one of its sidecars, is at the target; a folder among them is never replaced.
occupied() {
    taken=1 by=""
    for suffix in "" $sidecars; do
        exists "$1$suffix" || continue
        [ ! -d "$1$suffix" ] || folder=yes
        by=${by:-$1$suffix}
        taken=0
    done
    return "$taken"
}

# The database goes first: after a stop part way no name is left that opens without its log, and the next run sets
# the sidecars that stayed aside before it puts a database there.
set_aside() {
    old=$1.before-migration-$stamp
    for suffix in "" $sidecars; do
        ! exists "$old$suffix" || die "$old$suffix exists; it is not replaced"
    done
    for suffix in "" $sidecars; do
        exists "$1$suffix" || continue
        mv "$1$suffix" "$old$suffix"
        echo "replaced, the old one is $old$suffix"
    done
}

move_in() {
    make_dir "${2%/*}"
    mv "$1" "$2"
    chown "$owner:$group" "$2"
    chmod o-w "$2"
    moved=$((moved + 1))
}

# $1 is the name in --from without a sidecar suffix; the rest are the suffixes that arrived under it.
place_group() {
    relative=$1
    shift
    target=$to/$relative
    for suffix in "$@"; do
        if [ -L "$from/$relative$suffix" ]; then
            echo "not moved, it or a file it belongs to is a link: $relative$suffix"
            return 0
        fi
    done
    if in_the_way "$target"; then
        for suffix in "$@"; do echo "not moved, a file is where its folder would be: $relative$suffix"; done
        return 0
    fi
    folder=no
    if occupied "$target"; then
        # Only the database itself replaces what is there: a sidecar alone would join the wrong one.
        if [ "$replace" != yes ] || [ "$folder" = yes ] || [ -n "$1" ] || is_env_file "$relative"; then
            for suffix in "$@"; do
                if exists "$target$suffix"; then
                    echo "left as it was: $target$suffix"
                else
                    echo "not moved, its group is occupied by $by: $relative$suffix"
                fi
            done
            return 0
        fi
        set_aside "$target"
    fi
    # The database last: after a stop part way it is not there without its log, and the next run leaves the group.
    for suffix in "$@"; do
        [ -z "$suffix" ] || move_in "$from/$relative$suffix" "$target$suffix"
    done
    [ -n "$1" ] || move_in "$from/$relative" "$target"
}

# One arrived file: a sidecar whose database also arrived is handled with that database.
place() {
    relative=${1#"$from"/}
    exists "$1" || return 0
    for suffix in $sidecars; do
        base=${relative%"$suffix"}
        [ "$base" != "$relative" ] || continue
        case $base in "" | */) break ;; esac
        if exists "$from/$base" && [ ! -d "$from/$base" ]; then
            return 0
        fi
        place_group "$base" "$suffix"
        return 0
    done
    # The suffixes to move with it; the empty one is the database itself.
    set -- ""
    for suffix in $sidecars; do
        ! exists "$from/$relative$suffix" || set -- "$@" "$suffix"
    done
    place_group "$relative" "$@"
}

make_dir "$to"
# A name with a line break would be read as two paths: it is named, with ? for the break, and left.
find "$from" -name "*$newline*" -prune -exec sh -c \
    'printf "not moved, its name has a line break: %s\n" "$(printf %s "$1" | tr "\n" "?")"' sh {} \;
find "$from" -name "*$newline*" -prune -o ! -type d -print | {
    moved=0
    while IFS= read -r file; do
        place "$file"
    done
    echo "moved $moved files to $to"
}
find "$from" -type d -empty -delete
[ ! -d "$from" ] || echo "what was not moved is in $from"
