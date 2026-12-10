#!/usr/bin/env bash
# Restore a business backup into a scratch database and directory, verify it, clean up.
#
# Usage: scripts/restore_test_business.sh [backup-dir]   (default: the newest backup)
# Checks: archive checksums; pg_restore into research_business_restore; per-table row
# counts equal to the live database; every archived file restores with its recorded
# checksum. The scratch database and directory are removed afterwards.
set -euo pipefail

ROOT="${BUSINESS_ROOT:-$HOME/research-business}"
BACKUP="${1:-$(find "$ROOT/backups" -mindepth 1 -maxdepth 1 -type d | sort | tail -1)}"
SCRATCH_DB=research_business_restore
WORK="$(mktemp -d)"
psql_as() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -At "$@"; }
cleanup() {
  rm -rf "$WORK"
  psql_as -U research -d postgres -c "DROP DATABASE IF EXISTS $SCRATCH_DB" >/dev/null
}
trap cleanup EXIT

echo "backup: $BACKUP"
(cd "$BACKUP" && head -2 MANIFEST.sha256 | shasum -a 256 -c --quiet) && echo "archives: checksums match"

psql_as -U research -d postgres -c "DROP DATABASE IF EXISTS $SCRATCH_DB" >/dev/null
psql_as -U research -d postgres -c "CREATE DATABASE $SCRATCH_DB OWNER research_business" >/dev/null
docker compose exec -T postgres pg_restore -U research_business -d "$SCRATCH_DB" --no-owner --exit-on-error \
  < "$BACKUP/research_business.dump"
echo "database: restored into $SCRATCH_DB"

COUNTS="select string_agg(format('%s.%s=%s', schemaname, relname, n), ' ' order by schemaname, relname) from (
  select schemaname, relname, (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', schemaname, relname), false, true, '')))[1]::text as n
  from pg_stat_user_tables) t"
live="$(psql_as -U research_business -d research_business -c "$COUNTS")"
restored="$(psql_as -U research_business -d "$SCRATCH_DB" -c "$COUNTS")"
if [ "$live" != "$restored" ]; then
  echo "database: ROW COUNTS DIFFER"; diff <(tr ' ' '\n' <<<"$live") <(tr ' ' '\n' <<<"$restored"); exit 1
fi
echo "database: $(tr ' ' '\n' <<<"$live" | wc -l | tr -d ' ') tables, row counts equal ($(tr ' ' '\n' <<<"$live" | grep -E 'research\.(projects|runs|usage)=' | tr '\n' ' '))"

tar -xzf "$BACKUP/files.tgz" -C "$WORK"
files=$(tail -n +3 "$BACKUP/MANIFEST.sha256" | wc -l | tr -d ' ')
if [ "$files" -gt 0 ]; then
  (cd "$WORK" && tail -n +3 "$BACKUP/MANIFEST.sha256" | shasum -a 256 -c --quiet)
fi
echo "files: $files restored with matching checksums"
echo "restore test passed"
