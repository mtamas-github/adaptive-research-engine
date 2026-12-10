# Business research database (proposal, not created)

**Status:** set up 10 December 2026 as described below (approved). The role was created `NOSUPERUSER NOCREATEDB NOCREATEROLE`, and `CONNECT` on `research_business` was revoked from `PUBLIC`. Effective settings are checked by `scripts/check_business_env.py` before any migration or run; backups use `scripts/backup_business.sh` and are verified with `scripts/restore_test_business.sh`.

## Purpose

Actual business investigations get their own database, role, files and backups, apart from:
- the production `research` database (frozen; left unchanged);
- the disposable acceptance and regression databases (`research_test`, `research_m3replay_test`, `research_live_test`, marked `are:disposable-test-database`).

## Layout

| Part | Proposal |
|---|---|
| Database | `research_business` in the existing Postgres 17 container, owned by a separate login role `research_business` |
| Marker | `COMMENT ON DATABASE research_business IS 'are:business-database'`. The test suite and the disposable-only scripts accept only the disposable marker, so they refuse this database. |
| Schemas | `research` (application, via alembic) and `checkpoints` |
| Documents and reports | Outside the repository: `~/research-business/documents` (`ARE_STORAGE_DIR`) and `~/research-business/artifacts` (`ARE_ARTIFACT_DIR`; reports go to `artifacts/pipeline/`) |
| Briefs and permissions | `~/research-business/<project>/inputs/`, outside git. Client context in a brief is confidential and is not pushed with the code. |
| Settings | `.env.business` in the repository root, ignored by git (`.env.*`), holding only the database URLs and directories. Model and search keys stay in `.env`. |
| Backups | `~/research-business/backups/` plus an off-machine copy |

Sharing the container keeps operations simple. The cost: the Docker volume `research_postgres` holds production, disposable and business data together, so the separate business backups are essential. A separate container and volume is the alternative if stronger isolation is wanted.

## Setup commands (for approval; not run)

**1. Directories and a password**

```bash
mkdir -p ~/research-business/{documents,artifacts,backups} && chmod 700 ~/research-business
```

```bash
openssl rand -hex 24 > ~/research-business/.db-password && chmod 600 ~/research-business/.db-password
```

**2. Role, database, marker and schemas**

```bash
docker compose exec -T postgres psql -U research -d postgres -v ON_ERROR_STOP=1 -v pw="$(cat ~/research-business/.db-password)" <<'SQL'
CREATE ROLE research_business LOGIN PASSWORD :'pw';
CREATE DATABASE research_business OWNER research_business;
COMMENT ON DATABASE research_business IS 'are:business-database';
SQL
```

```bash
docker compose exec -T postgres psql -U research_business -d research_business -v ON_ERROR_STOP=1 -c "CREATE SCHEMA IF NOT EXISTS research; CREATE SCHEMA IF NOT EXISTS checkpoints;"
```

**3. Settings file**

```bash
PW=$(cat ~/research-business/.db-password); cat > .env.business <<EOF
ARE_DATABASE_URL=postgresql+asyncpg://research_business:${PW}@127.0.0.1:55432/research_business
ARE_CHECKPOINT_URL=postgresql://research_business:${PW}@127.0.0.1:55432/research_business?options=-csearch_path%3Dcheckpoints
ARE_STORAGE_DIR=${HOME}/research-business/documents
ARE_ARTIFACT_DIR=${HOME}/research-business/artifacts
EOF
chmod 600 .env.business
```

**4. Check the effective settings, then migrate**

Exported shell variables take precedence over `.env`, so business commands are run with `.env.business` sourced first:

```bash
set -a && . ./.env.business && set +a && uv run --env-file .env python -c "from research_engine.config import Settings; s=Settings(); print(s.database_url.split('@')[1], s.storage_dir, s.artifact_dir)"
```

The output must show `127.0.0.1:55432/research_business` and the two `~/research-business` directories. Then:

```bash
set -a && . ./.env.business && set +a && uv run --env-file .env research-engine db init
```

**5. Confirm production is untouched**

```bash
docker compose exec -T postgres psql -U research -d research -Atc "select version_num from alembic_version"
```

This should still be `e01a48b7c531`.

## Backups

`scripts/backup_business.sh` writes the database dump and a files archive under one timestamp with a checksum manifest, and prunes copies older than 14 days except the first of each month. `scripts/restore_test_business.sh` restores the newest backup into a scratch database and directory, compares every table's row count and every file's checksum, and removes the scratch copies. The individual commands are:

**Database** (custom format, restorable selectively):

```bash
docker compose exec -T postgres pg_dump -U research_business -d research_business -Fc > ~/research-business/backups/research_business-$(date +%Y%m%d-%H%M).dump
```

**Files** (documents, reports, inputs):

```bash
tar -czf ~/research-business/backups/files-$(date +%Y%m%d-%H%M).tgz -C ~/research-business documents artifacts $(cd ~/research-business && ls -d */inputs 2>/dev/null)
```

**Schedule:**
- before and after every paid business run, and daily while investigations are active (launchd or cron);
- keep 14 daily copies and one per month;
- copy the backups directory off the machine to encrypted storage of your choice (for example an encrypted Time Machine disk).

**Restore test** (monthly, and once after setup):

```bash
docker compose exec -T postgres createdb -U research -O research_business research_business_restore && docker compose exec -T postgres pg_restore -U research_business -d research_business_restore --no-owner < "$(ls -t ~/research-business/backups/research_business-*.dump | head -1)"
```

Compare table counts with the live database, then drop `research_business_restore`.

## Not covered here

- Creating the first project row and running any investigation: separate approval.
- Merging `controller-replacement` into `main` or migrating production: not proposed.
