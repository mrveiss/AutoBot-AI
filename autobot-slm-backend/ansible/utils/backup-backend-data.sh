#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# The backend's part of backup.sh (#24204): everything the backend keeps in its data folders, in a copy that only
# its owner can read. Sourced by backup.sh, which provides ANSIBLE_DIR, _INSTALL_ROOT, BACKEND_HOST, AIML_HOST and
# log().

# The host's own settings; the backend also resolves a relative path in them against this folder.
_BACKEND_DIR="$_INSTALL_ROOT/autobot-backend"
_BACKEND_ENV_FILE="$_BACKEND_DIR/.env"
# Chats and some databases have relative paths (data/chats), so they are here and not in the data folder.
_BACKEND_CODE_DATA_DIR="$_BACKEND_DIR/data"
# The data folder of a host whose settings name none.
_BACKEND_DATA_DIR="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["backend_data_dir"])' "$ANSIBLE_DIR/roles/backend/defaults/main.yml")"

# The folders that hold keys, wherever they lie; backup_backend_data sets them from the settings.
_BACKEND_DATA_FOLDERS=("$_BACKEND_DATA_DIR" "$_BACKEND_CODE_DATA_DIR")
# Where an entry that is left out is a link: the place it leads to, which is left out too. Set in the same way.
_BACKEND_LINKED_OUT=()

# Decided in #24204: no key is copied. A backup that held secrets.db together with its key would hand every stored
# secret to whoever gets the backup. The sign-in key is made again; secrets.key must be kept somewhere else.
_BACKEND_KEYS=(service-keys secrets.key security/sso_keys)
# Made again by the programs that use them. A core file is the memory of a process, keys included.
_BACKEND_RECREATED=(cores .cache media-work playwright-browsers celerybeat-schedule celerybeat-schedule-shm celerybeat-schedule-wal transcriber.lock)
# Files of users: copied as they are, never opened, whatever they contain.
_BACKEND_USER_FILES=(conversation_files workspaces file_manager_root sandbox_files_root)
# The settings that place a folder or a database, each with the name of its copy. The transcriber's folder is first:
# its recordings and its database are often inside it (#20489).
_BACKEND_PLACES=(
    TRANSCRIBER_DATA_DIR:transcriber AUTOBOT_UPLOAD_DIR:transcriber-uploads
    AUTOBOT_STORAGE_DIR:conversation_files AUTOBOT_WORKSPACES_DIR:workspaces
)
_BACKEND_DATABASES=(AUTOBOT_DB_PATH:conversation_files AUTOBOT_TRANSCRIBER_DB_PATH:transcriber)
# Our own names for folders on the backend; like the settings, they are compared by where they really are.
_BACKEND_FOLDERS=(_BACKEND_DIR _BACKEND_CODE_DATA_DIR _BACKEND_DATA_DIR)

# Prints the settings that say where the backend keeps its data, and no other line of the file.
_backend_settings() {
    local file
    printf -v file '%q' "$_BACKEND_ENV_FILE"
    ssh "autobot@$BACKEND_HOST" "grep -E '^[[:space:]]*(export[[:space:]]+)?(AUTOBOT_DATA_DIR|AUTOBOT_DB_PATH|AUTOBOT_STORAGE_DIR|AUTOBOT_WORKSPACES_DIR|TRANSCRIBER_DATA_DIR|AUTOBOT_TRANSCRIBER_DB_PATH|AUTOBOT_UPLOAD_DIR)[[:space:]]*=' $file || [ \$? -eq 1 ]"
}

# Prints the path that setting $2 holds in the settings $1, made absolute; nothing when it is not set. A ".." in it
# stays: what it means depends on the links before it, which only the backend can follow (_where_they_are).
_backend_setting() {
    local value
    value=$(sed -nE "s/^[[:space:]]*(export[[:space:]]+)?$2[[:space:]]*=[[:space:]]*//p" <<<"$1" | tail -n 1)
    value="${value%"${value##*[![:space:]]}"}"
    value="${value%\"}"
    value="${value#\"}"
    value="${value%\'}"
    value="${value#\'}"
    [[ -n "$value" ]] || return 0
    [[ "$value" == /* ]] || value="$_BACKEND_DIR/$value"
    echo "$value"
}

# Prints the settings $1 and our own folders, each with the place it really names: links on the backend are followed.
_where_they_are() {
    local settings="$1" setting path arguments=""
    for setting in "${_BACKEND_FOLDERS[@]}"; do
        printf -v arguments '%s %q %q' "$arguments" "$setting" "${!setting}"
    done
    for setting in AUTOBOT_DATA_DIR "${_BACKEND_PLACES[@]%%:*}" "${_BACKEND_DATABASES[@]%%:*}"; do
        path=$(_backend_setting "$settings" "$setting")
        [[ -z "$path" ]] || printf -v arguments '%s %q %q' "$arguments" "$setting" "$path"
    done
    ssh "autobot@$BACKEND_HOST" "set --$arguments; while [ \$# -gt 1 ]; do place=\$(realpath -m -- \"\$2\") || exit 1; printf '%s=\"%s\"\\n' \"\$1\" \"\$place\"; shift 2; done"
}

# Looks through the backend folder $1 and prints a line for each file that needs care: "database PATH" for a SQLite
# file, told by its first bytes and not by its name, and "link PATH" for a link that leaves the folder. Of the first $2
# entries that follow only the entry itself is looked at, and the rest of them are not looked at at all. Entries are
# paths relative to the folder. Fails when the folder cannot be read.
_remote_special_files() {
    local arguments
    printf -v arguments ' %q' "$@"
    ssh "autobot@$BACKEND_HOST" "python3 -$arguments" <<'PY'
import os, sys

root, count, entries = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
not_opened, left_out = set(entries[:count]), set(entries[count:])
inside = os.path.join(os.path.realpath(root), "")


def stop_at_the_root(error):
    if error.filename == root:
        raise error


def say(kind, path):
    sys.stdout.buffer.write(kind + b" " + os.fsencode(os.path.relpath(path, root)) + b"\n")


for folder, folders, files in os.walk(root, onerror=stop_at_the_root):
    inner = "" if folder == root else os.path.relpath(folder, root) + "/"
    folders[:] = [name for name in folders if inner + name not in left_out]
    files = [name for name in files if inner + name not in left_out]
    found = [os.path.join(folder, name) for name in folders + files]
    folders[:] = [name for name in folders if inner + name not in not_opened]
    for path in found:
        if os.path.islink(path):
            if not os.path.realpath(path).startswith(inside):
                say(b"link", path)
            continue
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as head:
                is_database = head.read(16) == b"SQLite format 3\0"
        except OSError:
            continue  # rsync copies or reports it
        if is_database:
            say(b"database", path)
PY
}

# Writes a copy of the database $1 on the backend to stdout. It is taken with SQLite's backup API,
# because a plain copy of a database in use can be inconsistent.
# The first line is the copy's size in bytes, so that a cut or empty transfer is seen.
_remote_sqlite_snapshot() {
    local path
    printf -v path '%q' "$1"
    ssh "autobot@$BACKEND_HOST" "python3 - $path" <<'PY'
import contextlib, os, shutil, sqlite3, sys, tempfile
from urllib.parse import quote

with tempfile.TemporaryDirectory(dir="/var/tmp") as workdir:  # /tmp can be memory, and a database can be large
    copy = f"{workdir}/snapshot.db"
    with contextlib.closing(sqlite3.connect(f"file:{quote(sys.argv[1])}?mode=ro", uri=True)) as source:
        with contextlib.closing(sqlite3.connect(copy)) as target:
            source.backup(target)
    sys.stdout.buffer.write(b"%d\n" % os.path.getsize(copy))
    with open(copy, "rb") as snapshot:
        shutil.copyfileobj(snapshot, sys.stdout.buffer)
PY
}

# Writes the snapshot of the database $1 to $2; non-zero unless all of it arrived and it is not empty.
_receive_sqlite_snapshot() {
    (
        umask 077
        set -o pipefail
        _remote_sqlite_snapshot "$1" | {
            read -r size || true
            cat > "$2" && [[ "$size" =~ ^[1-9][0-9]*$ ]] && [[ "$(wc -c < "$2")" -eq "$size" ]]
        }
    )
}

# Exits non-zero when the database copy $1 does not pass SQLite's quick check.
_sqlite_copy_is_sound() {
    python3 - "$1" <<'PY'
import contextlib, sqlite3, sys

try:
    with contextlib.closing(sqlite3.connect(sys.argv[1])) as db:
        sound = db.execute("PRAGMA quick_check").fetchall() == [("ok",)]
except sqlite3.Error:
    sound = False
sys.exit(0 if sound else 1)
PY
}

# Copies the database $1 on the backend to the local file $2 and checks the copy; an unsound one is kept aside.
backup_backend_database() {
    local source="$1" copy="$2"
    (umask 077 && mkdir -p "$(dirname "$copy")") || return 1
    if ! _receive_sqlite_snapshot "$source" "$copy"; then
        if [[ -s "$copy" ]]; then mv -f "$copy" "$copy.failed-check"; else rm -f "$copy"; fi
        log "ERROR" "❌ The copy of the database $source is incomplete"
        return 1
    fi
    if ! (umask 077 && _sqlite_copy_is_sound "$copy"); then
        mv -f "$copy" "$copy.failed-check"
        log "ERROR" "❌ The copy of $source failed SQLite's check; it is kept as $copy.failed-check"
        return 1
    fi
}

# Prints the rsync pattern that matches the path $1 only: in a pattern *, ? and [ stand for other characters.
_rsync_pattern() {
    if [[ "$1" == *[*?[]* ]]; then
        sed 's/[][*?\\]/\\&/g' <<<"$1"
    else
        echo "$1"
    fi
}

# Copies the files of the backend folder $1 into the local folder $2, with the rsync options $3...
_copy_backend_files() {
    local source="$1" target="$2" status=0
    shift 2
    { mkdir -p "$target" && chmod 700 "$target"; } || return 1
    # -s passes the folder's name to the other side as it is, never through its shell.
    rsync -a -s --compress --chmod=go-rwx "$@" "autobot@$BACKEND_HOST:$source/" "$target/" || status=$?
    # 24: a file was deleted while the copy ran, which is normal on a host in use.
    [[ "$status" -eq 0 || "$status" -eq 24 ]] && return 0
    log "ERROR" "❌ Copying $source failed (rsync status $status)"
    return 1
}

# Prints the entries $2... of the folder $1, and of each data folder inside it, as paths relative to $1.
_entries_in() {
    local folder="$1" place inner name
    shift
    for place in "$folder" "${_BACKEND_DATA_FOLDERS[@]}"; do
        _lies_in "$place" "$folder" || continue
        inner="${place#"$folder"}"
        inner="${inner#/}"
        for name in "$@"; do
            echo "${inner:+$inner/}$name"
        done
    done | sort -u
}

# Prints what a copy of the folder $1 leaves out, as paths relative to it.
_left_out_of() {
    local place
    _entries_in "$1" "${_BACKEND_KEYS[@]}" "${_BACKEND_RECREATED[@]}" || return 1
    for place in "${_BACKEND_LINKED_OUT[@]}"; do
        [[ "$place" != "$1"/* ]] || echo "${place#"$1"/}"
    done
    ! _lies_in "$_BACKEND_ENV_FILE" "$1" || echo "${_BACKEND_ENV_FILE#"$1"/}"
    # On one machine the models are in the default folder too, and backup_models copies them from there.
    [[ "$BACKEND_HOST" != "$AIML_HOST" || "$1" != "$_BACKEND_DATA_DIR" ]] || echo models
}

# Prints the places on the backend that the left-out entries of the data folders lead to by a link, one per line.
_places_linked_out() {
    local folder listed name arguments
    printf -v arguments ' %q' "$_BACKEND_ENV_FILE"
    for folder in "${_BACKEND_DATA_FOLDERS[@]}"; do
        listed=$(_left_out_of "$folder") || return 1
        while IFS= read -r name; do
            printf -v arguments '%s %q' "$arguments" "$folder/$name"
        done <<<"$listed"
    done
    ssh "autobot@$BACKEND_HOST" "for place in$arguments; do real=\$(realpath -m -- \"\$place\") || exit 1; [ \"\$real\" = \"\$place\" ] || printf '%s\\n' \"\$real\"; done"
}

# Copies the backend's data folder $1 into the local folder $2. $3 holds the databases the settings name, one per line:
# in a folder of users, where no file is opened, they are known by that name only.
_backup_backend_folder() {
    local source="$1" target="$2" databases="$3" database special kind name pattern listed failed=0
    local -a left_out not_opened excludes=()
    # Checked before it is used: with an empty list the keys would be copied.
    listed=$(_left_out_of "$source") && [[ -n "$listed" ]] || return 1
    mapfile -t left_out <<<"$listed"
    listed=$(_entries_in "$source" "${_BACKEND_USER_FILES[@]}") || return 1
    mapfile -t not_opened <<<"$listed"
    if [[ " ${left_out[*]} " == *" models "* ]]; then
        log "INFO" "$source/models is not copied with the data: --models and --full copy it"
    fi
    if ! special=$(_remote_special_files "$source" "${#not_opened[@]}" "${not_opened[@]}" "${left_out[@]}"); then
        log "ERROR" "❌ The backend's data folder $source was not found or cannot be read"
        return 1
    fi

    for name in "${left_out[@]}"; do
        excludes+=("--exclude=$(_rsync_pattern "/$name")")
    done
    for name in "${not_opened[@]}"; do
        while IFS= read -r database; do
            [[ "$database" != "$source/$name"/* ]] || _lies_in "$database" "${left_out[@]/#/$source/}" || special+=$'\n'"database ${database#"$source"/}"
        done <<<"$databases"
    done
    # The databases first: every file they list is then already on disk when the files are copied.
    while IFS=' ' read -r kind name; do
        case "$kind" in
            "") ;;
            database)
                backup_backend_database "$source/$name" "$target/$name" || failed=1
                pattern=$(_rsync_pattern "/$name")
                excludes+=("--exclude=$pattern" "--exclude=$pattern-wal" "--exclude=$pattern-shm" "--exclude=$pattern-journal")
                ;;
            link)
                log "ERROR" "❌ $source/$name is a link to another place; what it points to is not in this backup"
                failed=1
                ;;
            *)
                log "ERROR" "❌ Unexpected answer from the backend while its data folder was read: $kind $name"
                failed=1
                ;;
        esac
    done <<<"$special"
    _copy_backend_files "$source" "$target" "${excludes[@]}" || failed=1
    return "$failed"
}

# True when the path $1 is one of the folders $2... or lies inside one.
_lies_in() {
    local path="$1" folder
    shift
    for folder in "$@"; do
        [[ "$path/" != "${folder%/}"/* ]] || return 0
    done
    return 1
}

# Says so and succeeds when the setting $1 names a place $2 that a copy of one of the folders $3... leaves out.
_names_a_place_left_out() {
    local setting="$1" path="$2" folder name left_out
    shift 2
    for folder in "$@"; do
        left_out=$(_left_out_of "$folder") || return 0
        while IFS= read -r name; do
            _lies_in "$path" "$folder/$name" || continue
            log "ERROR" "❌ $setting is $path, inside $folder/$name, which is not copied with the data"
            return 0
        done <<<"$left_out"
    done
    _lies_in "$path" "${_BACKEND_LINKED_OUT[@]}" || return 1
    log "ERROR" "❌ $setting is $path, where a link in a data folder leads that is not copied with the data"
}

# Fails when a setting in $1 names a place inside the folders $2... that their copy leaves out.
_no_setting_names_a_place_left_out() {
    local settings="$1" setting path failed=0
    shift
    for setting in "${_BACKEND_PLACES[@]%%:*}" "${_BACKEND_DATABASES[@]%%:*}"; do
        path=$(_backend_setting "$settings" "$setting")
        [[ -n "$path" ]] || continue
        ! _names_a_place_left_out "$setting" "$path" "$@" || failed=1
    done
    return "$failed"
}

# Says so when the setting $1 names a place $2 that is not on the backend. Only a warning: the role names places in the
# data folder that are made at their first use. Fails when the backend cannot be asked.
_say_when_missing() {
    local path answer
    printf -v path '%q' "$2"
    answer=$(ssh "autobot@$BACKEND_HOST" "[ -e $path ] || echo missing") || return 1
    [[ -z "$answer" ]] || log "WARN" "⚠️ $1 is $2, which was not found; nothing of it is in this backup"
}

# Copies to $1 what the settings $2 place outside the folders $4..., which are copied already. $3 holds the databases
# the settings name, one per line.
_backup_backend_places_outside() {
    local out="$1" settings="$2" databases="$3" place path folder transcriber="" failed=0
    local -a excludes
    shift 3
    for place in "${_BACKEND_PLACES[@]}"; do
        path=$(_backend_setting "$settings" "${place%%:*}")
        [[ -n "$path" ]] || continue
        if _lies_in "$path" "$@"; then
            _say_when_missing "${place%%:*}" "$path" || failed=1
            continue
        fi
        for folder in "$@"; do
            if [[ "$folder" != "$transcriber" ]] && _lies_in "$folder" "$path"; then
                log "ERROR" "❌ ${place%%:*} is $path, which holds a data folder and its keys; it is not copied"
                failed=1
                continue 2
            fi
        done
        if _names_a_place_left_out "${place%%:*}" "$path" "$_BACKEND_DATA_DIR"; then
            failed=1
        elif [[ "$place" == TRANSCRIBER_DATA_DIR:* ]]; then
            _backup_backend_folder "$path" "$out/backend-transcriber" "$databases" || failed=1
            transcriber="$path"
            set -- "$@" "$path"
        else
            excludes=()  # the transcriber's folder is copied already, its database as a database
            for folder in "${_BACKEND_LINKED_OUT[@]}" "$transcriber"; do
                [[ "$folder" != "$path"/* ]] || excludes+=("--exclude=$(_rsync_pattern "${folder#"$path"}")")
            done
            _copy_backend_files "$path" "$out/backend-${place##*:}" "${excludes[@]}" || failed=1
        fi
    done
    for place in "${_BACKEND_DATABASES[@]}"; do
        path=$(_backend_setting "$settings" "${place%%:*}")
        [[ -n "$path" ]] || continue
        if _lies_in "$path" "$@"; then
            _say_when_missing "${place%%:*}" "$path" || failed=1
        else
            backup_backend_database "$path" "$out/backend-database/${place##*:}.db" || failed=1
        fi
    done
    _no_setting_names_a_place_left_out "$settings" "$@" || failed=1
    return "$failed"
}

# Copies the backend's data into folders under $1; non-zero unless all of it is there.
backup_backend_data() {
    local out="$1" settings data_dir databases place folder failed=0
    if ! settings=$(_backend_settings); then
        log "ERROR" "❌ Could not read $_BACKEND_ENV_FILE on the backend; copying the default data folders only"
        settings=""
        failed=1
    fi
    if ! settings=$(_where_they_are "$settings"); then
        log "ERROR" "❌ Could not see where the backend's data folders are; nothing of them is copied"
        return 1
    fi
    for folder in "${_BACKEND_FOLDERS[@]}"; do
        printf -v "$folder" '%s' "$(_backend_setting "$settings" "$folder")"
    done
    _BACKEND_ENV_FILE="$_BACKEND_DIR/.env"

    data_dir=$(_backend_setting "$settings" AUTOBOT_DATA_DIR)
    data_dir="${data_dir:-$_BACKEND_DATA_DIR}"
    if [[ "$data_dir" == / ]]; then
        log "ERROR" "❌ AUTOBOT_DATA_DIR is $data_dir, which is not a data folder; nothing is copied"
        return 1
    fi
    # The default folder too: it can lie inside the one that is set, and what is left out is left out at every place.
    _BACKEND_DATA_FOLDERS=("$data_dir" "$_BACKEND_CODE_DATA_DIR" "$_BACKEND_DATA_DIR")
    if ! place=$(_places_linked_out); then
        log "ERROR" "❌ Could not see where the links among the backend's keys lead; nothing is copied"
        return 1
    fi
    [[ -z "$place" ]] || mapfile -t _BACKEND_LINKED_OUT <<<"$place"
    ! _names_a_place_left_out AUTOBOT_DATA_DIR "$data_dir" "$_BACKEND_DATA_DIR" "$_BACKEND_CODE_DATA_DIR" || return 1
    ! _names_a_place_left_out "The backend's own data folder" "$_BACKEND_CODE_DATA_DIR" "$data_dir" || return 1
    databases=$(for place in "${_BACKEND_DATABASES[@]}"; do _backend_setting "$settings" "${place%%:*}"; done)
    _backup_backend_folder "$data_dir" "$out/backend" "$databases" || failed=1
    if ! _lies_in "$_BACKEND_CODE_DATA_DIR" "$data_dir"; then
        _backup_backend_folder "$_BACKEND_CODE_DATA_DIR" "$out/backend-code-data" "$databases" || failed=1
    fi
    _backup_backend_places_outside "$out" "$settings" "$databases" "$data_dir" "$_BACKEND_CODE_DATA_DIR" || failed=1

    log "INFO" "Not in this backup: the backend's keys (${_BACKEND_KEYS[*]}). Keep a copy of secrets.key somewhere else"
    [[ "$failed" -ne 0 ]] || log "INFO" "✅ Backend data backup completed from $data_dir and $_BACKEND_CODE_DATA_DIR"
    return "$failed"
}
