#!/usr/bin/env bash
# Back up the business database and its files together, under one timestamp.
#
# Usage: scripts/backup_business.sh            (from the repository root, Docker running)
# Env:   BUSINESS_ROOT (default ~/research-business), KEEP_DAYS (default 14)
#
# Writes to $BUSINESS_ROOT/backups/<stamp>/:
#   research_business.dump  pg_dump custom format of the whole business database
#   files.tgz               documents/, artifacts/ and every */inputs/ directory
#   MANIFEST.sha256         checksums of every archived file and of the two archives
# Backups older than KEEP_DAYS are removed, except the first one of each month.
set -euo pipefail

ROOT="${BUSINESS_ROOT:-$HOME/research-business}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="$ROOT/backups/$STAMP"
mkdir -p "$OUT"
chmod 700 "$ROOT/backups"

docker compose exec -T postgres pg_dump -U research_business -d research_business -Fc \
  > "$OUT/research_business.dump"

cd "$ROOT"
inputs=()
while IFS= read -r dir; do inputs+=("$dir"); done < <(find . -mindepth 2 -maxdepth 2 -type d -name inputs | sort)
find documents artifacts "${inputs[@]}" -type f -print0 | sort -z | xargs -0 shasum -a 256 \
  > "$OUT/files.sha256" || true
tar -czf "$OUT/files.tgz" documents artifacts "${inputs[@]}"
(cd "$OUT" && shasum -a 256 research_business.dump files.tgz && cat files.sha256) > "$OUT/MANIFEST.sha256"
rm "$OUT/files.sha256"
chmod -R go-rwx "$OUT"

# Retention: keep KEEP_DAYS days, plus the first backup of each month.
find "$ROOT/backups" -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" | sort | while read -r old; do
  month="$(basename "$old" | cut -c1-6)"
  first="$(find "$ROOT/backups" -mindepth 1 -maxdepth 1 -type d -name "${month}*" | sort | head -1)"
  [ "$old" != "$first" ] && rm -rf "$old"
done

echo "$OUT"
