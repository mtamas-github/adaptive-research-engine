import { useSystem } from "@/api/hooks";
import { KV, PageHeader, Query, Section, Stat, Unavailable } from "@/components/common";
import { Alert, Badge, Table, TBody, TD, TH, THead, TR } from "@/components/ui";
import { ago, label } from "@/lib/utils";
import { JobsTable } from "./runs";

export function SystemPage() {
  const q = useSystem();
  return (
    <>
      <PageHeader title="System" description="Installation, schema, worker and model configuration. No secrets are shown." />
      <Query q={q}>
        {(s) => {
          const worker = s.worker as { running_jobs: Parameters<typeof JobsTable>[0]["jobs"]; lease_live: boolean; last_claim: string | null; note: string };
          const pending = s.expected_revision && s.revision !== s.expected_revision;
          return (
            <div className="flex flex-col gap-5">
              {pending ? (
                <Alert tone="warning" title="Database schema differs from this code">
                  The database is at {s.revision ?? "unknown"}, the code expects {s.expected_revision}. Migrations are never applied automatically; apply them
                  deliberately with <code>research-engine db upgrade</code> after a backup.
                </Alert>
              ) : null}
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Stat label="Projects" value={s.counts.projects ?? 0} />
                <Stat label="Runs" value={s.counts.runs ?? 0} />
                <Stat label="Queued jobs" value={s.counts.queued_jobs ?? 0} />
                <Stat
                  label="Worker"
                  value={worker.running_jobs.length ? <Badge tone="violet">busy</Badge> : <Badge>idle or stopped</Badge>}
                  hint={worker.last_claim ? `last claim ${ago(worker.last_claim)}` : "no claims recorded"}
                />
              </div>
              <div className="grid gap-5 xl:grid-cols-2">
                <Section title="Installation">
                  <KV
                    items={[
                      ["Database", <span className="font-mono text-xs">{s.database}</span>],
                      ["Schema revision", <span className="font-mono text-xs">{s.revision ?? <Unavailable />}</span>],
                      ["Expected revision", <span className="font-mono text-xs">{s.expected_revision ?? <Unavailable />}</span>],
                      ["Artifact directory", <span className="font-mono text-xs">{s.artifact_dir ?? <Unavailable />}</span>],
                      ["Document storage", <span className="font-mono text-xs">{s.storage_dir}</span>],
                      ["Configuration", <span className="font-mono text-xs">{s.config_dir}</span>],
                      ["API token", s.auth_required ? "required" : "not configured (local only)"],
                    ]}
                  />
                </Section>
                <Section title="Worker" description={worker.note}>
                  {worker.running_jobs.length ? <JobsTable jobs={worker.running_jobs} /> : <p className="text-sm text-muted-foreground">No job is running.</p>}
                  <p className="mt-3 text-xs text-muted-foreground">
                    Start it with <code>research-engine worker run</code> or <code>docker compose up worker</code>. One job runs at a time; an
                    interrupted job is never retried automatically.
                  </p>
                </Section>
              </div>
              <Section title="Model profiles">
                <Table>
                  <THead>
                    <TR>
                      <TH>Profile</TH>
                      <TH>Provider</TH>
                      <TH>Model</TH>
                      <TH>Default roles</TH>
                      <TH>Context</TH>
                      <TH>Max output</TH>
                      <TH>Approval</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {s.models.map((m) => (
                      <TR key={m.name}>
                        <TD className="font-mono text-xs">{m.name}</TD>
                        <TD className="text-xs">{m.provider}</TD>
                        <TD className="text-xs">{m.model}</TD>
                        <TD className="text-xs">{m.roles.map(label).join(", ") || "—"}</TD>
                        <TD className="text-xs tabular-nums">{m.max_context_chars.toLocaleString()} chars</TD>
                        <TD className="text-xs tabular-nums">{m.max_output_tokens.toLocaleString()} tokens</TD>
                        <TD>{m.requires_approval ? <Badge tone="amber">required</Badge> : <Badge>not required</Badge>}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </Section>
            </div>
          );
        }}
      </Query>
    </>
  );
}
