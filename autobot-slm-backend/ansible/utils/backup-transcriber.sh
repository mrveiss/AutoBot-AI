#!/bin/bash
# Copyright 2025-2026 mrveiss
# SPDX-License-Identifier: Apache-2.0
#
# The transcriber's part of backup.sh (#20489). Its recordings and database live in their own state folder,
# beside the backend's data/ folder and not inside it. Sourced by backup.sh, which provides ANSIBLE_DIR,
# _INSTALL_ROOT, BACKEND_HOST and log().

# The data folder of a host whose backend environment file names none.
_BACKEND_DATA_DIR="$(python3 -c 'import sys, yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["backend_data_dir"])' "$ANSIBLE_DIR/roles/backend/defaults/main.yml")"
# The host's own settings; the backend also resolves a relative path in them against this folder.
_BACKEND_DIR="$_INSTALL_ROOT/autobot-backend"
_BACKEND_ENV_FILE="$_BACKEND_DIR/.env"
# Where the store was before #23511; a host keeps it there until its relocation is approved.
TRANSCRIBER_LEGACY_DIR="$_BACKEND_DIR/data/transcriber"
TRANSCRIBER_DB_FILE="transcriber.db"

# Writes a copy of the database $1 on the backend to stdout. It is taken with SQLite's backup API,
# because a plain copy of a database in use can be inconsistent.
# The first line is the copy's size in bytes, so that a cut or empty transfer is seen.
_remote_sqlite_snapshot() {
    local path
    printf -v path '%q' "$1"
    ssh "autobot@$BACKEND_HOST" "python3 - $path" <<'PY'
import contextlib, os, pathlib, shutil, sqlite3, sys, tempfile

# as_uri() escapes "%", "?" and "#", which SQLite would otherwise read as part of the address and not of the name
source_uri = pathlib.Path(sys.argv[1]).absolute().as_uri() + "?mode=ro"
with tempfile.TemporaryDirectory() as workdir:
    copy = f"{workdir}/snapshot.db"
    with contextlib.closing(sqlite3.connect(source_uri, uri=True)) as source:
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

# Prints database, files, absent or hidden for the backend folder $1; hidden is one that cannot be looked at.
_transcriber_store_state() {
    local folder
    printf -v folder '%q' "$1"
    ssh "autobot@$BACKEND_HOST" "d=$folder; if [ -f \"\$d/$TRANSCRIBER_DB_FILE\" ]; then echo database; elif [ -d \"\$d\" ]; then echo files; else q=\$(dirname \"\$d\"); while [ ! -e \"\$q\" ]; do q=\$(dirname \"\$q\"); done; if [ ! -L \"\$d\" ] && [ -x \"\$q\" ]; then echo absent; else echo hidden; fi; fi"
}

# Copies the database file $1 on the backend into the local folder $2 and checks the copy.
_backup_transcriber_database() {
    local source="$1" copy="$2/$TRANSCRIBER_DB_FILE"
    { mkdir -p "$2" && chmod 700 "$2"; } || return 1
    if ! _receive_sqlite_snapshot "$source" "$copy"; then
        if [[ -s "$copy" ]]; then mv -f "$copy" "$copy.failed-check"; else rm -f "$copy"; fi
        log "WARN" "⚠️ Transcriber database backup failed or is incomplete for $source"
        return 1
    fi
    if ! (umask 077 && _sqlite_copy_is_sound "$copy"); then
        mv -f "$copy" "$copy.failed-check"
        log "ERROR" "❌ The copy of $source failed SQLite's check; it is kept as $copy.failed-check"
        return 1
    fi
}

# Copies the store in the backend folder $1 into the local folder $2, readable by its owner only.
# A folder that does not exist is not an error; one that cannot be looked at is.
backup_transcriber_store() {
    local source="$1" target="$2" state failed=0
    state=$(_transcriber_store_state "$source") || state="hidden"
    case "$state" in
        database | files) ;;
        absent)
            log "INFO" "No transcriber data at $source"
            return 0
            ;;
        *) # hidden, or an answer that is none of these, as when the remote shell prints something of its own
            log "WARN" "⚠️ Could not look for transcriber data in $source"
            return 1
            ;;
    esac

    { mkdir -p "$target" && chmod 700 "$target"; } || return 1
    # The database first: every recording it lists is then already on disk when the files are copied.
    if [[ "$state" == "database" ]]; then
        _backup_transcriber_database "$source/$TRANSCRIBER_DB_FILE" "$target" || failed=1
    fi
    # -s passes the folder's name to the other side as it is, never through its shell.
    if ! rsync -a -s --compress --chmod=D700,F600 --exclude="/$TRANSCRIBER_DB_FILE*" "autobot@$BACKEND_HOST:$source/" "$target/"; then
        log "WARN" "⚠️ Transcriber recordings backup failed for $source"
        return 1
    fi
    [[ "$failed" -eq 0 ]] || return 1
    log "INFO" "✅ Transcriber data backup completed for $source"
}

# Prints the settings that place the store, from the backend's environment file, or no-env-file. It fails when the
# file cannot be looked at: a link that leads nowhere it can see, or a folder above it that cannot be entered.
_transcriber_host_settings() {
    local keys='^(AUTOBOT_DATA_DIR|TRANSCRIBER_DATA_DIR|AUTOBOT_TRANSCRIBER_DB_PATH|AUTOBOT_UPLOAD_DIR)='
    local file
    printf -v file '%q' "$_BACKEND_ENV_FILE"
    ssh "autobot@$BACKEND_HOST" "if [ -e $file ]; then grep -E '$keys' $file || [ \$? -eq 1 ]; else q=\$(dirname $file); while [ ! -e \"\$q\" ]; do q=\$(dirname \"\$q\"); done; [ ! -L $file ] && [ -x \"\$q\" ] && echo no-env-file; fi"
}

# Prints the path that setting $2 holds in the settings $1, made absolute; nothing when it is not set.
_transcriber_setting() {
    local value
    value=$(sed -n "s/^$2=//p" <<<"$1" | tail -n 1)
    value="${value%\"}"
    value="${value#\"}"
    value="${value%\'}"
    value="${value#\'}"
    case "$value" in
        "" | /*) echo "$value" ;;
        *) echo "$_BACKEND_DIR/$value" ;;
    esac
}

# Copies every place the backend keeps transcriber data into folders under $1.
backup_transcriber_data() {
    local out="$1" settings data_dir chosen database uploads failed=0
    if ! settings=$(_transcriber_host_settings); then
        log "WARN" "⚠️ Could not read $_BACKEND_ENV_FILE; only the default transcriber folders are copied"
        settings=""
        failed=1
    elif [[ "$settings" == "no-env-file" ]]; then
        log "WARN" "⚠️ No $_BACKEND_ENV_FILE on the backend; check the install root. Only the default folders are copied"
        settings=""
    fi

    chosen=$(_transcriber_setting "$settings" TRANSCRIBER_DATA_DIR)
    if [[ -n "$chosen" ]]; then
        backup_transcriber_store "$chosen" "$out/transcriber" || failed=1
    else
        data_dir=$(_transcriber_setting "$settings" AUTOBOT_DATA_DIR)
        backup_transcriber_store "${data_dir:-$_BACKEND_DATA_DIR}/transcriber" "$out/transcriber" || failed=1
        backup_transcriber_store "$TRANSCRIBER_LEGACY_DIR" "$out/transcriber-legacy" || failed=1
    fi

    database=$(_transcriber_setting "$settings" AUTOBOT_TRANSCRIBER_DB_PATH)
    if [[ -n "$database" ]]; then
        _backup_transcriber_database "$database" "$out/transcriber-db" || failed=1
    fi
    uploads=$(_transcriber_setting "$settings" AUTOBOT_UPLOAD_DIR)
    if [[ -n "$uploads" ]]; then
        backup_transcriber_store "$uploads" "$out/transcriber-uploads" || failed=1
    fi
    return "$failed"
}
