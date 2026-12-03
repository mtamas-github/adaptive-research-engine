"""Unpaid disposable PostgreSQL migration round-trip; never touches application records.

Run: uv run python scripts/check_planning_migration.py
Uses the configured PostgreSQL server and creates/drops only its uniquely named test DB.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from research_engine.config import Settings


def main() -> None:
    url = make_url(Settings().database_url)
    if url.host not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Migration probe is restricted to a local PostgreSQL server")
    name = "are_planning_probe_" + uuid.uuid4().hex
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(
        hide_password=False
    )
    target = url.set(database=name)
    sync = target.set(drivername="postgresql").render_as_string(hide_password=False)
    env = {**os.environ, "ARE_DATABASE_URL": target.render_as_string(hide_password=False)}
    root = Path(__file__).resolve().parents[1]

    def migrate(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            env=env,
            cwd=root,
            check=True,
            capture_output=True,
        )

    with psycopg.connect(admin, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        migrate("upgrade", "6e61d55ebdb9")
        with psycopg.connect(sync) as connection:
            project_id, task_id = uuid.uuid4(), uuid.uuid4()
            connection.execute(
                "INSERT INTO research.projects(id,name,description,status,settings,version,provenance) VALUES(%s,'migration-probe','','active','{}',1,'{}')",
                [project_id],
            )
            connection.execute(
                "INSERT INTO research.tasks(id,project_id,text,canonical_key,status,priority,information_value,estimated_cost,depth,attempt_count,reason,completion_criteria,version,provenance) VALUES(%s,%s,'Retain old task','probe','pending',50,1,1,0,0,'probe','criterion',1,'{}')",
                [task_id, project_id],
            )
            legacy_run_id = uuid.uuid4()
            connection.execute(
                "INSERT INTO research.runs(id,project_id,status,mode,config_hash,settings,wave,version,provenance) VALUES(%s,%s,'failed','synthetic','probe','{}',0,1,'{}')",
                [legacy_run_id, project_id],
            )
            legacy_before = connection.execute(
                "SELECT row_to_json(r) FROM research.runs r WHERE id=%s", [legacy_run_id]
            ).fetchone()[0]
            connection.execute("CREATE TABLE checkpoints.migration_probe(value text)")
            connection.execute("INSERT INTO checkpoints.migration_probe VALUES('retained')")
        migrate("upgrade", "head")
        migrate("check")
        with psycopg.connect(sync) as connection:
            assert connection.execute("SELECT id FROM research.tasks").fetchone()[0] == task_id
            assert (
                connection.execute("SELECT value FROM checkpoints.migration_probe").fetchone()[0]
                == "retained"
            )
        with psycopg.connect(sync) as connection:
            after = connection.execute(
                "SELECT row_to_json(r) FROM research.runs r WHERE id=%s", [legacy_run_id]
            ).fetchone()[0]
            assert all(after[k] == v for k, v in legacy_before.items())
            assert after["active_seconds"] is None and after["active_started_at"] is None
            connection.execute(
                "UPDATE research.runs SET active_seconds=12 WHERE id=%s", [legacy_run_id]
            )
        try:
            migrate("downgrade", "9d2b708c1a44")
        except subprocess.CalledProcessError as exc:
            assert b"archive active processing timing" in exc.stderr
        else:
            raise AssertionError("Downgrade must refuse to erase active processing history")
        with psycopg.connect(sync) as connection:
            assert (
                connection.execute(
                    "SELECT active_seconds FROM research.runs WHERE id=%s", [legacy_run_id]
                ).fetchone()[0]
                == 12
            )
            # This is disposable synthetic probe data, explicitly cleared for round-trip QA.
            connection.execute(
                "UPDATE research.runs SET active_seconds=NULL WHERE id=%s", [legacy_run_id]
            )
        migrate("downgrade", "6e61d55ebdb9")
        migrate("upgrade", "head")
        migrate("check")
        with psycopg.connect(sync) as connection:
            assert connection.execute("SELECT count(*) FROM research.tasks").fetchone()[0] == 1
            assert (
                connection.execute("SELECT value FROM checkpoints.migration_probe").fetchone()[0]
                == "retained"
            )
        with psycopg.connect(sync) as connection:
            run_id = uuid.uuid4()
            connection.execute(
                "INSERT INTO research.runs(id,project_id,status,mode,config_hash,settings,wave,version,provenance) VALUES(%s,%s,'completed','synthetic','probe','{}',0,1,'{}')",
                [run_id, project_id],
            )
            connection.execute(
                "INSERT INTO research.investigation_plans(id,project_id,run_id,event_key,stage,status,payload,context,applied_changes,version,provenance) VALUES(%s,%s,%s,'probe','initial','applied','{}','{}','{}',1,'{}')",
                [uuid.uuid4(), project_id, run_id],
            )
        try:
            migrate("downgrade", "6e61d55ebdb9")
        except subprocess.CalledProcessError:
            pass
        else:
            raise AssertionError("Downgrade must refuse to erase strategy history")
        with psycopg.connect(sync) as connection:
            assert (
                connection.execute("SELECT count(*) FROM research.investigation_plans").fetchone()[
                    0
                ]
                == 1
            )
        print(
            "Planning/active-time migration round-trip, ORM comparison and history-preserving downgrade refusals passed; legacy run, task and checkpoints retained"
        )
    finally:
        with psycopg.connect(admin, autocommit=True) as connection:
            connection.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


if __name__ == "__main__":
    main()
