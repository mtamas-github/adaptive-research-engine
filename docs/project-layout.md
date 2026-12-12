# Project files and authority

For a clean installation, set both `ARE_STORAGE_DIR=projects` and `ARE_ARTIFACT_DIR=projects`. The example environment sets both. Existing installations can keep their historical roots until their data is archived. Historical database receipts contain absolute paths.

```text
projects/<project UUID>/
  inputs/                         reviewed project definition, original inputs and publisher policy notes
  objects/<hash-prefix>/<sha256>   immutable imported bytes, receipts, document revisions and report artifacts
  runs/<run UUID>/
    execution.log                 optional CLI transcript
    exports/<UTC timestamp>/
      research/                   consolidated report, evidence, passages and coverage
      technical/                  operation diagnostics, model settings and financial receipts
      manifest.json
```

The PostgreSQL project owns the knowledge, source permissions, task states, decisions, budget ledger and audit trail. Pipeline runs resume from their persisted state in that database. The database stores the hash and location of each managed object. Exported files are read-only views. Exporting a second time creates a new timestamped view. Keep credentials in the application environment and shared migrations, model profiles and operating documentation at application level.

Before project creation a reviewed definition can live in a named folder under `projects/`. After import, place its inputs under the assigned UUID or link the UUID's `inputs` directory to that reviewed input directory. The application freezes the specification hash and effective settings at import. This avoids a second editable definition. A new import starts with its own UUID and empty research knowledge.

After a run, use `research-engine run export-research RUN_ID` to write the default project-scoped export. An explicit `--output` is a manual export destination. Private exports can contain licensed material. Use the existing redistribution option for an external export.

## Private regression fixtures

The Git checkpoint includes the regression code. Recorded private provider inputs and research extracts live in `tests/fixtures` and the legacy tests' fixture directory. These are test inputs only. For a fresh checkout, restore the validated private regression-fixtures archive from the final development backup before running the full suite. Keep integration databases separate from production and set `ARE_TEST_DATABASE_URL` explicitly.
