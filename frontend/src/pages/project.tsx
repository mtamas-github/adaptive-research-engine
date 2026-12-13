import * as React from "react";
import { Link, NavLink, Route, Routes, useParams } from "react-router-dom";
import { ArrowRight, ListChecks, Play } from "lucide-react";
import { api, type Overview, type Workspace } from "@/api/client";
import { useCommand, useConfiguration, useOverview } from "@/api/hooks";
import {
  CoverageBadge,
  CriterionBadge,
  Empty,
  errorText,
  KV,
  LifecycleBadge,
  Money,
  PageHeader,
  Query,
  ReportBadge,
  RunStateBadge,
  Section,
  Stat,
  StopBadge,
  Unavailable,
  useNotify,
  VerificationBadge,
} from "@/components/common";
import { Alert, Badge, Button, Table, TBody, TD, TH, THead, TR } from "@/components/ui";
import { ago, cn, label, usd, when } from "@/lib/utils";
import { WorkspaceForm } from "./projects";
import { InvestigationsTab } from "./investigation";
import { KnowledgeTab, ConsolidationTab } from "./knowledge";
import { DocumentsTab } from "./documents";
import { ProjectRunsTab } from "./runs";
import { ResourcesTab } from "./resources";
import { PlansTab } from "./plan";

const TABS = [
  ["", "Overview"],
  ["plans", "Plan"],
  ["investigations", "Investigations"],
  ["knowledge", "Knowledge"],
  ["documents", "Documents"],
  ["runs", "Run history"],
  ["resources", "Resources"],
  ["consolidation", "Consolidation"],
  ["settings", "Configuration"],
] as const;

export function ProjectLayout() {
  const { pid = "" } = useParams();
  const overview = useOverview(pid);
  const name = overview.data?.project.name ?? "Project";
  return (
    <>
      <PageHeader
        title={name}
        crumbs={[{ label: "Projects", to: "/" }, { label: name }]}
        description={overview.data?.workspace.objective || overview.data?.project.description}
        actions={
          overview.data?.project.status === "archived" ? <Badge>archived</Badge> : null
        }
      />
      <nav className="mb-5 flex gap-1 overflow-x-auto border-b" aria-label="Project sections">
        {TABS.map(([path, text]) => (
          <NavLink
            key={path}
            to={`/projects/${pid}${path ? `/${path}` : ""}`}
            end={!path}
            className={({ isActive }) =>
              cn(
                "-mb-px whitespace-nowrap border-b-2 border-transparent px-3 py-2 text-sm text-muted-foreground hover:text-foreground",
                isActive && "border-primary font-medium text-foreground",
              )
            }
          >
            {text}
          </NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<Query q={overview} rows={6}>{(o) => <OverviewTab o={o} />}</Query>} />
        <Route path="plans" element={<PlansTab pid={pid} />} />
        <Route path="investigations" element={<InvestigationsTab pid={pid} />} />
        <Route path="knowledge/*" element={<KnowledgeTab pid={pid} />} />
        <Route path="documents" element={<DocumentsTab pid={pid} />} />
        <Route path="runs" element={<ProjectRunsTab pid={pid} />} />
        <Route path="resources" element={<ResourcesTab pid={pid} />} />
        <Route path="consolidation" element={<ConsolidationTab pid={pid} />} />
        <Route path="settings" element={<ConfigurationTab pid={pid} />} />
      </Routes>
    </>
  );
}

function OverviewTab({ o }: { o: Overview }) {
  const pid = o.project.id;
  const criteriaTotal = Object.values(o.criteria).reduce((a, b) => a + b, 0);
  const active = o.recent_runs.filter((r) => r.state === "running" || r.state === "waiting_on_child" || r.state === "interrupted");
  return (
    <div className="flex flex-col gap-5">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Investigations" value={o.investigations.length} hint={<CoverageSummary o={o} />} />
        <Stat
          label="Criteria assessed"
          value={criteriaTotal}
          hint={
            <span className="flex flex-wrap gap-1">
              {Object.entries(o.criteria).map(([k, n]) => (
                <span key={k}>
                  {label(k)} {n}
                </span>
              ))}
            </span>
          }
        />
        <Stat label="Open knowledge gaps" value={o.open_gap_count} hint="From each investigation's latest plan" />
        <Stat label="Recorded expenditure" value={<Money value={o.recorded_usd} />} hint="Provider usage records, all runs" />
      </div>

      {active.length ? (
        <Section title="Active and interrupted executions" actions={<Link className="text-xs text-primary hover:underline" to="/activity">All active work</Link>}>
          <RunsMini runs={active} />
        </Section>
      ) : null}

      <div className="grid gap-5 xl:grid-cols-[3fr_2fr]">
        <Section
          title="Plan"
          description={
            o.plan
              ? `Approved revision ${o.plan.revision} · ${when(o.plan.approved_at)}`
              : "No approved plan. Investigations can still be run from the CLI or continued here."
          }
          actions={
            <Button asChild size="sm" variant="outline">
              <Link to={o.plan ? `/projects/${pid}/plans/${o.plan.id}` : `/projects/${pid}/plans`}>
                <ListChecks /> {o.plan ? "Open plan" : o.draft_plans ? `${o.draft_plans} draft(s)` : "Start a plan"}
              </Link>
            </Button>
          }
        >
          {o.next.length ? (
            <div className="flex flex-col divide-y">
              {o.next.map((n) => (
                <div key={n.key} className="flex flex-wrap items-center gap-3 py-2">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium">{n.title}</div>
                    <div className="truncate text-xs text-muted-foreground">{n.question}</div>
                    {!n.eligible && n.reasons.length ? <div className="text-[11px] text-amber-700 dark:text-amber-400">{n.reasons.join("; ")}</div> : null}
                  </div>
                  <CoverageBadge value={n.coverage} />
                  <span className="text-xs text-muted-foreground">cap {usd(n.max_usd)}</span>
                  {n.eligible ? (
                    <Button asChild size="sm">
                      <Link to={`/projects/${pid}/plans/${o.plan?.id}`}>
                        <Play /> Run
                      </Link>
                    </Button>
                  ) : null}
                </div>
              ))}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">{o.plan ? "No remaining approved investigations." : "Nothing scheduled."}</p>
          )}
        </Section>

        <Section title="Investigations">
          {o.investigations.length ? (
            <div className="flex flex-col divide-y">
              {o.investigations.map((i) => (
                <Link key={i.id} to={`/projects/${pid}/investigations/${i.id}`} className="flex flex-col gap-1 py-2 hover:bg-muted/40">
                  <div className="line-clamp-2 text-sm">{i.question}</div>
                  <div className="flex flex-wrap gap-1">
                    {i.role ? <Badge tone="outline">{i.role}</Badge> : null}
                    <LifecycleBadge value={i.lifecycle} />
                    <CoverageBadge value={i.coverage} />
                  </div>
                </Link>
              ))}
            </div>
          ) : (
            <Empty title="No investigations yet" />
          )}
        </Section>
      </div>

      <div className="grid gap-5 xl:grid-cols-2">
        <Section
          title="Latest verified findings"
          actions={<Link className="text-xs text-primary hover:underline" to={`/projects/${pid}/knowledge`}>All findings</Link>}
        >
          {o.latest_findings.length ? (
            <ul className="flex flex-col gap-2.5">
              {o.latest_findings.map((f) => (
                <li key={f.evidence_id} className="text-sm">
                  <Link to={`/evidence/${f.evidence_id}`} className="hover:underline">
                    {f.text}
                  </Link>
                  <div className="mt-0.5 flex items-center gap-1.5 text-[11px] text-muted-foreground">
                    <VerificationBadge value={f.verification} />
                    <span className="truncate">{f.source.publisher || f.source.title}</span>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="No findings recorded" />
          )}
        </Section>
        <Section
          title={`Open knowledge gaps (${o.open_gap_count})`}
          actions={<Link className="text-xs text-primary hover:underline" to={`/projects/${pid}/knowledge/gaps`}>All gaps</Link>}
        >
          {o.open_gaps.length ? (
            <ul className="flex flex-col gap-2">
              {o.open_gaps.map((g) => (
                <li key={`${g.investigation_id}-${g.id}`} className="text-sm">
                  <div>{g.text}</div>
                  <div className="text-[11px] text-muted-foreground">
                    {g.id} · {label(g.status)} · {g.attempts ?? 0} attempt(s)
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="No open gaps" />
          )}
        </Section>
      </div>

      <div className="grid gap-5 xl:grid-cols-2">
        <Section title="Recent runs" actions={<Link className="text-xs text-primary hover:underline" to={`/projects/${pid}/runs`}>Run history</Link>}>
          <RunsMini runs={o.recent_runs} />
        </Section>
        <Section title="Latest documents" actions={<Link className="text-xs text-primary hover:underline" to={`/projects/${pid}/documents`}>All documents</Link>}>
          {o.documents.length ? (
            <ul className="flex flex-col gap-2">
              {o.documents.map((d) => (
                <li key={d.id} className="flex items-center gap-2 text-sm">
                  <Badge tone="outline">{label(d.type)}</Badge>
                  <Link to={`/projects/${pid}/documents?doc=${encodeURIComponent(d.id)}`} className="min-w-0 flex-1 truncate hover:underline">
                    {d.title}
                  </Link>
                  <ReportBadge value={d.report_state} />
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="No documents" />
          )}
        </Section>
      </div>
    </div>
  );
}

function CoverageSummary({ o }: { o: Overview }) {
  const counts: Record<string, number> = {};
  o.investigations.forEach((i) => (counts[i.coverage] = (counts[i.coverage] ?? 0) + 1));
  return (
    <span className="flex flex-wrap gap-1">
      {Object.entries(counts).map(([k, n]) => (
        <span key={k}>
          {label(k)} {n}
        </span>
      ))}
    </span>
  );
}

export function RunsMini({ runs }: { runs: Overview["recent_runs"] }) {
  if (!runs.length) return <Empty title="No runs" />;
  return (
    <div className="flex flex-col divide-y">
      {runs.map((r) => (
        <Link key={r.id} to={`/runs/${r.id}`} className="flex flex-wrap items-center gap-2 py-2 hover:bg-muted/40">
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm">{r.question || r.investigation || `Run ${r.id.slice(0, 8)}`}</div>
            <div className="text-[11px] text-muted-foreground">
              {r.kind} · started {ago(r.started_at)} · round {r.round}
            </div>
          </div>
          <RunStateBadge value={r.state} />
          {r.stop_reason ? <StopBadge value={r.stop_reason} /> : null}
          <span className="w-20 text-right text-xs tabular-nums text-muted-foreground">
            <Money value={r.spend.total} />
          </span>
        </Link>
      ))}
    </div>
  );
}

function ConfigurationTab({ pid }: { pid: string }) {
  const config = useConfiguration(pid);
  return <Query q={config}>{(c) => <ConfigurationForm c={c} pid={pid} />}</Query>;
}

function ConfigurationForm({ c, pid }: { c: NonNullable<ReturnType<typeof useConfiguration>["data"]>; pid: string }) {
  const notify = useNotify();
  const [workspace, setWorkspace] = React.useState<Workspace>(c.workspace);
  const [name, setName] = React.useState(c.project.name);
  const save = useCommand((body: object) => api.patch(`/projects/${pid}`, body));
  const dirty = JSON.stringify(workspace) !== JSON.stringify(c.workspace) || name !== c.project.name;
  return (
    <div className="grid gap-5 xl:grid-cols-[3fr_2fr]">
      <Section
        title="Project workspace"
        description="Defaults for future plans and executions. Running and historical executions keep their frozen briefs."
      >
        <div className="flex flex-col gap-4">
          <label className="flex flex-col gap-1.5 text-xs font-medium">
            Project name
            <input className="h-9 rounded-md border border-input bg-card px-3 text-sm font-normal" value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <WorkspaceForm value={workspace} onChange={setWorkspace} />
          {save.error ? <Alert tone="error">{errorText(save.error)}</Alert> : null}
          <div className="flex justify-between gap-2">
            <Button
              variant="outline"
              onClick={() =>
                save.mutate(
                  { status: c.project.status === "archived" ? "active" : "archived" },
                  { onSuccess: () => notify("success", c.project.status === "archived" ? "Project restored" : "Project archived") },
                )
              }
            >
              {c.project.status === "archived" ? "Restore project" : "Archive project"}
            </Button>
            <Button disabled={!dirty || save.isPending} onClick={() => save.mutate({ name, workspace }, { onSuccess: () => notify("success", "Workspace saved") })}>
              Save workspace
            </Button>
          </div>
        </div>
      </Section>
      <div className="flex flex-col gap-5">
        <Section title="Engine configuration" description="Read from the engine's configuration directory; change it there.">
          <KV
            items={[
              ["Execution profile", c.execution_profile ?? <Unavailable text="default" />],
              ["Acquisition permissions", `${c.acquisition_permissions} rule(s)`],
              ["Other project settings", c.other_settings.length ? c.other_settings.join(", ") : <Unavailable text="none" />],
              ["Created", when(c.project.created_at)],
            ]}
          />
        </Section>
        <Section title="Default models by role">
          <Table>
            <THead>
              <TR>
                <TH>Role</TH>
                <TH>Profile</TH>
              </TR>
            </THead>
            <TBody>
              {Object.entries(c.default_models).map(([role, profile]) => (
                <TR key={role}>
                  <TD className="text-xs">{label(role)}</TD>
                  <TD className="font-mono text-xs">{profile || <Unavailable />}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </Section>
        <Section title="Model profiles">
          <div className="flex flex-col gap-1.5">
            {c.models.map((m) => (
              <div key={m.name} className="flex flex-wrap items-center gap-2 text-xs">
                <span className="font-mono">{m.name}</span>
                <span className="text-muted-foreground">
                  {m.provider} · {m.model}
                </span>
                {m.requires_approval ? <Badge tone="amber">needs approval</Badge> : null}
              </div>
            ))}
          </div>
        </Section>
      </div>
    </div>
  );
}

export function CriteriaTable({ criteria, compact }: { criteria: { id: string; key: string; text: string; status: string; answer?: string | null; gaps?: string[]; stale?: boolean; exhausted?: boolean; evidence_ids?: string[]; search_value?: string | null }[]; compact?: boolean }) {
  if (!criteria.length) return <Empty title="No criteria recorded" />;
  return (
    <div className="flex flex-col divide-y">
      {criteria.map((c) => (
        <div key={c.key} className="flex flex-col gap-1 py-2.5">
          <div className="flex flex-wrap items-start gap-2">
            <span className="font-mono text-[11px] text-muted-foreground">{c.id}</span>
            <span className="min-w-0 flex-1 text-sm">{c.text}</span>
            <CriterionBadge value={c.status} />
            {c.stale ? <Badge tone="amber">stale</Badge> : null}
            {c.exhausted ? <Badge tone="red">search exhausted</Badge> : null}
          </div>
          {!compact && c.answer ? <p className="pl-8 text-xs text-muted-foreground">{c.answer}</p> : null}
          {!compact && (c.gaps?.length || c.evidence_ids?.length) ? (
            <div className="pl-8 text-[11px] text-muted-foreground">
              {c.evidence_ids?.length ?? 0} evidence · {c.gaps?.length ?? 0} gap(s)
              {c.search_value ? ` · further search value: ${label(c.search_value)}` : ""}
            </div>
          ) : null}
        </div>
      ))}
    </div>
  );
}

export function GoLink({ to, children }: { to: string; children: React.ReactNode }) {
  return (
    <Link to={to} className="inline-flex items-center gap-1 text-xs text-primary hover:underline">
      {children} <ArrowRight className="size-3" />
    </Link>
  );
}

