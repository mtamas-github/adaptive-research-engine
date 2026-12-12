# Clean crop and drought acceptance project

> Historical procedure for the retired strategic controller: `run start` no longer exists. Its records remain readable and exportable; new research uses `pipeline run`.

The original M3 specification and reviewed publisher permissions are in [inputs](inputs/project.yaml). The specification contains one objective with six acceptance criteria, mandatory Hungarian and English discovery, zero seed tasks, zero selected source URLs and zero imported documents. The permission rules identify publisher domains and paths where research may be undertaken.

Use the existing `m3-hungary-crop-yields-and-drought-admission` profile. Its $2 allocation funds one investigation, including reporting. Active processing limits are 3,600 seconds for the investigation and 3,660 for the enclosing run. Extraction and coverage use Luna Low. Independent verification and factual reporting use Terra Medium. Research-only mode and the final factual review remain in force. Review waiting time is excluded.

## Approval and execution

After approval of the inventory, verify the archive and the absence of new work. Reset the operational schemas using the existing database migrations. Confirm zero project, run, usage and checkpoint rows before importing. Set the two store roots to `projects` for every production command in this clean environment. Preserve all other credential settings.

```sh
export ARE_STORAGE_DIR=projects ARE_ARTIFACT_DIR=projects
.venv/bin/research-engine project create --spec projects/m3-clean-acceptance/inputs/project.yaml
```

Use the project UUID printed by import. Create its `inputs` link to `../m3-clean-acceptance/inputs` inside `projects/<project UUID>/`. Separate paid approval is required before this single run.

```sh
.venv/bin/research-engine run start "$PROJECT_ID" --profile m3-hungary-crop-yields-and-drought-admission --allow-paid
```

Let the run reach its own terminal state or ordinary human-review boundary. Leave the code, source choices, limits, verdicts and responses as executed. Use the run UUID printed at start for the unpaid export.

```sh
.venv/bin/research-engine run export-research "$RUN_ID"
```

Score technical execution from the native outcome and receipts, completeness from the six criteria and methodological obligations, and report quality from the consolidated narrative, source references, date/geography qualifications and unresolved questions. A partial factual result retains its partial status. A deterministic fallback alone does not demonstrate successful writer synthesis.
