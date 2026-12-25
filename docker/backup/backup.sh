#!/bin/sh
set -eu
set -o pipefail

BACKUP_DIR=${BACKUP_DIR:-/backups}
RECIPIENTS_FILE=${BACKUP_RECIPIENTS_FILE:-/run/secrets/backup_recipients}
# A second place for each archive. It is optional and only used when it is a directory.
COPY_DIR=${BACKUP_COPY_DIR:-/copies}
# This file has to be there, so that a network share that is not mounted is not mistaken for it.
COPY_MARK=bs-manager-second-place
BACKUP_AT=${BACKUP_AT:-02:30}
KEEP_DAYS=${BACKUP_KEEP_DAYS:-7}
KEEP_WEEKS=${BACKUP_KEEP_WEEKS:-4}
KEEP_MONTHS=${BACKUP_KEEP_MONTHS:-3}
RETRY_SECONDS=3600

fail() {
    echo "backup: $1" >&2
    exit 1
}

# Only names produced by create_archive count for scheduling, freshness and retention.
managed_archive() {
    [ -f "$1" ] && [ ! -L "$1" ] && [ -s "$1" ] || return 1
    case "${1##*/}" in
        bs-manager-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]-[0-9][0-9]-[0-9][0-9]Z-????????????????.age) ;;
        *) return 1 ;;
    esac
    suffix=${1##*/}
    suffix=${suffix#*Z-}
    case "${suffix%.age}" in *[!0-9a-f]*) return 1 ;; esac
    return 0
}

newest_archive() {
    newest=
    for candidate in "$BACKUP_DIR"/bs-manager-*.age; do
        managed_archive "$candidate" || continue
        [ -z "$newest" ] && newest=$candidate && continue
        [ "$candidate" -nt "$newest" ] && newest=$candidate
    done
    echo "$newest"
}

check_freshness() {
    max_hours=${1:-36}
    case "$max_hours" in
        ''|*[!0-9]*) fail "freshness limit must be a positive number of hours" ;;
    esac
    [ "$max_hours" -gt 0 ] || fail "freshness limit must be a positive number of hours"
    newest=$(newest_archive)
    [ -n "$newest" ] || fail "no encrypted backup archive found"
    backup_epoch=$(stat -c %Y "$newest" 2>/dev/null) || fail "could not read newest archive modification time"
    now_epoch=$(date -u +%s)
    age_seconds=$((now_epoch - backup_epoch))
    [ "$age_seconds" -ge 0 ] || fail "newest archive timestamp is in the future"
    [ "$age_seconds" -le $((max_hours * 3600)) ] || fail "newest encrypted archive exceeds freshness limit"
    echo "Encrypted backup freshness check passed."
}

if [ "${1:-}" = "--check-freshness" ]; then
    [ "$#" -le 2 ] || fail "usage: backup.sh --check-freshness [max-age-hours]"
    check_freshness "${2:-36}"
    exit 0
fi
[ "$#" -eq 0 ] || { [ "$#" -eq 1 ] && [ "$1" = "--schedule" ]; } || fail "usage: backup.sh [--schedule | --check-freshness [max-age-hours]]"

: "${PGHOST:?PGHOST is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGPASSFILE:?PGPASSFILE is required}"
export PGCONNECT_TIMEOUT="${PGCONNECT_TIMEOUT:-15}"
[ -r "$PGPASSFILE" ] || fail "password file is missing or unreadable"
[ -r "$RECIPIENTS_FILE" ] || fail "recipient file is missing or unreadable"
[ -d "$BACKUP_DIR" ] && [ -w "$BACKUP_DIR" ] || fail "backup directory is not writable"
case "$BACKUP_AT" in
    [01][0-9]:[0-5][0-9]|2[0-3]:[0-5][0-9]) ;;
    *) fail "BACKUP_AT must be a time such as 02:30" ;;
esac
for number in "$KEEP_DAYS" "$KEEP_WEEKS" "$KEEP_MONTHS"; do
    case "$number" in ''|*[!0-9]*|????*) fail "the numbers of archives to keep must be between 0 and 999" ;; esac
done
[ "$KEEP_DAYS" -gt 0 ] || fail "BACKUP_KEEP_DAYS must be at least 1"

umask 077

# Tell the application how this attempt went. A backup is not worth less because this fails.
record() {
    psql --no-psqlrc --no-password --quiet --set=ON_ERROR_STOP=1 --set=ok="$1" --set=size="$2" --set=copied="$3" \
        --dbname="$PGDATABASE" >/dev/null 2>&1 <<'SQL' || echo "backup: this attempt could not be noted in the database" >&2
INSERT INTO backup_run (ok, size, copied) VALUES (:'ok', nullif(:'size', '')::bigint, :'copied');
DELETE FROM backup_run WHERE finished_at < now() - interval '400 days';
SQL
}

create_archive() (
    partial_base=
    partial=
    cleanup() {
        [ -z "$partial" ] || rm -f -- "$partial"
        [ -z "$partial_base" ] || rm -f -- "$partial_base"
    }
    trap cleanup EXIT
    trap 'exit 1' HUP INT TERM
    partial_base=$(mktemp "$BACKUP_DIR/.bs-manager-backup.XXXXXXXX") || fail "could not create private partial archive"
    partial="$partial_base.partial"
    mv -- "$partial_base" "$partial" || fail "could not prepare private partial archive"
    partial_base=

    stamp=$(date -u +%Y-%m-%dT%H-%M-%SZ)
    suffix=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
    final="$BACKUP_DIR/bs-manager-$stamp-$suffix.age"

    if ! pg_dump --no-password --format=custom --no-owner --no-acl --dbname="$PGDATABASE" \
        | age --encrypt --recipients-file "$RECIPIENTS_FILE" >"$partial"; then
        fail "database dump or encryption failed; partial archive removed"
    fi

    # A hard link publishes the completed file atomically and refuses to overwrite.
    ln -- "$partial" "$final" || fail "could not publish encrypted archive without overwriting"
    echo "Encrypted backup created: $(basename "$final")"
)

# Bring the second place up to date, including archives it missed before. Each copy is read back and compared.
copy_archives() (
    [ -d "$COPY_DIR" ] || exit 1
    [ -f "$COPY_DIR/$COPY_MARK" ] || fail "the second place has no file named $COPY_MARK, so it may not be mounted"
    copying=
    trap '[ -z "$copying" ] || rm -f -- "$copying"' EXIT
    trap 'exit 1' HUP INT TERM
    for archive in "$BACKUP_DIR"/bs-manager-*.age; do
        name=${archive##*/}
        [ -f "$archive" ] || continue
        [ ! -e "$COPY_DIR/$name" ] || continue
        copying="$COPY_DIR/.$name.partial"
        cp -- "$archive" "$copying" && sync "$copying" || fail "could not write to the second place"
        [ "$(sha256sum <"$archive")" = "$(sha256sum <"$copying")" ] || fail "the copy in the second place differs from the archive"
        mv -- "$copying" "$COPY_DIR/$name" || fail "could not finish the copy in the second place"
        copying=
        echo "Copied to the second place: $name"
    done
)

# Keep every archive of the last days that have one, then the newest of each of the last weeks and months.
# Only files named by this script are considered.
remove_old() {
    # Only the temporary files used by create_archive and copy_archives.
    temp='.bs-manager-backup.[a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9][a-zA-Z0-9]'
    find "$1" -maxdepth 1 -type f -mmin +1440 \( \
        -name "$temp" -o -name "$temp.partial" -o -name '.bs-manager-*.age.partial' \) -exec rm -f -- {} +
    for archive in "$1"/bs-manager-*.age; do
        name=${archive##*/}
        managed_archive "$archive" || continue
        day=${name#bs-manager-}
        day=${day%%T*}
        week=$(date -u -d "$day 12:00" +%G-%V 2>/dev/null) || continue
        echo "$name $day $week ${day%-*}"
    done | sort -r | awk -v days="$KEEP_DAYS" -v weeks="$KEEP_WEEKS" -v months="$KEEP_MONTHS" '
        { keep = $2 in day }
        !keep && d < days { day[$2]; d++; keep = 1 }
        !($3 in week) && w < weeks { week[$3]; w++; keep = 1 }
        !($4 in month) && m < months { month[$4]; m++; keep = 1 }
        !keep { print $1 }' | while read -r name; do
        rm -f -- "$1/$name" && echo "Old archive removed: $name"
    done
}

# Returns 1 without a new archive, and 2 when only the second place failed.
attempt() {
    if ! create_archive; then
        record false "" false
        return 1
    fi
    size=$(stat -c %s "$(newest_archive)" 2>/dev/null) || size=
    if copy_archives; then
        record true "$size" true
    else
        record true "$size" false
        [ ! -d "$COPY_DIR" ] || return 2
    fi
}

# Whether the last scheduled time has no archive yet. Holds after a restart or a night with the server off.
due() {
    now=$(date +%s)
    today=$(date +%Y-%m-%d)
    planned=$(date -d "$today $BACKUP_AT" +%s) || return 1
    if [ "$planned" -gt "$now" ]; then
        noon=$(date -d "$today 12:00" +%s) || return 1
        yesterday=$(date -d "@$((noon - 86400))" +%Y-%m-%d) || return 1
        planned=$(date -d "$yesterday $BACKUP_AT" +%s) || return 1
    fi
    newest=$(newest_archive)
    [ -z "$newest" ] || [ "$(stat -c %Y "$newest" 2>/dev/null || echo 0)" -lt "$planned" ]
}

if [ "$#" -eq 0 ]; then
    attempt
    exit $?
fi

pause() {
    sleep "$1" &
    wait $!
}
trap 'exit 0' HUP INT TERM
echo "A backup every day at $BACKUP_AT ($(date +%Z)). Keeping $KEEP_DAYS days, $KEEP_WEEKS weeks and $KEEP_MONTHS months."
while :; do
    if ! due; then
        pause 60
        continue
    fi
    result=0
    attempt || result=$?
    if [ "$result" -eq 1 ]; then
        echo "backup: trying again in an hour" >&2
        pause "$RETRY_SECONDS"
        continue
    fi
    remove_old "$BACKUP_DIR"
    [ "$result" -ne 0 ] || [ ! -d "$COPY_DIR" ] || remove_old "$COPY_DIR"
done
