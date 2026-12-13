import * as React from "react";
import { Link, NavLink, Route, Routes, useLocation, useParams } from "react-router-dom";
import { ArrowRight, ListChecks, Play } from "lucide-react";
import { api, type Overview, type ProjectConfiguration, type Workspace } from "@/api/client";
import { useCommand, useConfiguration, useOverview } from "@/api/hooks";
import {
  Empty,
  errorText,
  InvestigationName,
  JobBadge,
  KV,
  Money,
  PageHeader,
  Query,
  RunStateBadge,
  Section,
  StopBadge,
  Unavailable,
  useNotify,
} from "@/components/common";
import { InvestigationDigest, overviewAssessments } from "@/components/assessments";
import { ProjectVisuals } from "@/components/project-visuals";
import { ExpandText, Toggle, useViewState } from "@/components/reading";
import { Alert, Badge, Button, Table, TBody, TD, TH, THead, TR } from "@/components/ui";
import { ago, cn, label, preview, usd, when } from "@/lib/utils";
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
  const { pathname } = useLocation();
  const tabs = React.useRef<HTMLElement>(null);
  React.useLayoutEffect(() => {
    const nav = tabs.current;
    const active = nav?.querySelector<HTMLElement>('[aria-current="page"]');
    if (!nav || !active) return;
    const left = active.offsetLeft;
    if (left < nav.scrollLeft || left + active.offsetWidth > nav.scrollLeft + nav.clientWidth) {
      nav.scrollLeft = left - (nav.clientWidth - active.offsetWidth) / 2;
    }
  }, [pathname]);
  const objective = overview.data?.workspace.objective || overview.data?.project.description;
  const name = overview.data?.project.name ?? "Project";
  return (
    <>
      <PageHeader
        title={name}
        crumbs={[{ label: "Projects", to: "/" }]}
        description={pathname === `/projects/${pid}` && objective && <ExpandText id="objective" text={objective} limit={150} />}
        actions={
          overview.data?.project.status === "archived" ? <Badge>archived</Badge> : null
        }
      />
      <nav ref={tabs} className="relative mb-6 flex gap-1 overflow-x-auto border-b" aria-label="Project sections">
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
      <Routes key={pid}>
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
  const assessments = overviewAssessments(o);
  // The newest executive summary of each investigation, plus programme summaries.
  const seen = new Set<string>();
  const summaries = o.documents.filter((d) => {
    if (d.type === "programme_summary") return true;
    if (d.type !== "summary" || seen.has(d.investigation_id ?? d.id)) return false;
    seen.add(d.investigation_id ?? d.id);
    return true;
  });
  const [recent, setRecent] = useViewState<boolean>("recent", false);
  const [next, setNext] = useViewState<boolean>("next", false);
  const nextCount = o.next.length + o.continuations.length + o.ready_to_close.length;
  const otherSummaries = summaries.filter((d) => !o.investigations.some((i) => i.id === d.investigation_id));
  return (
    <div className="flex flex-col gap-7">
      {o.notices.length ? <ProjectNotices notices={o.notices} pid={pid} /> : null}
      <ProjectVisuals o={o} assessments={assessments} />

      <Section title="Investigations" description="Each preview shows an excerpt from one recorded answer."
        actions={<div className="flex flex-wrap gap-4">
          <GoLink to={`/projects/${pid}/investigations`}>All investigations</GoLink>
          <GoLink to={`/projects/${pid}/consolidation`}>Consolidation</GoLink>
        </div>}>
        {o.investigations.length ? (
          <div className="divide-y">
            {o.investigations.map((i) => (
              <InvestigationDigest key={i.id} pid={pid} investigation={i} criteria={Array.from(assessments.get(i.id)?.values() ?? [])}
                summaries={summaries.filter((d) => d.investigation_id === i.id)} />
            ))}
          </div>
        ) : <Empty title="No investigations yet" />}
        {otherSummaries.map((d) => (
          <Link key={d.id} className="mt-3 block text-sm text-primary hover:underline" title={d.title}
            to={`/projects/${pid}/documents?doc=${encodeURIComponent(d.id)}`}>
            {preview(d.investigation_title || d.title)} · {when(d.date)}
          </Link>
        ))}
      </Section>
      <div className="grid gap-6 xl:grid-cols-2">
        <Section
          title="Current activity"
          actions={<GoLink to="/activity">Active work</GoLink>}
        >
          {o.active_jobs.length || o.active_runs.length ? (
            <div className="flex flex-col gap-3">
              {o.active_jobs.length ? (
                <ul className="flex flex-col divide-y">
                  {o.active_jobs.map((j) => (
                    <li key={j.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
                      <span className="min-w-0 flex-1 truncate">{j.question || j.item_key || label(j.kind)}</span>
                      <JobBadge value={j.status} />
                      <span className="text-sm text-muted-foreground">queued {ago(j.created_at)}</span>
                    </li>
                  ))}
                </ul>
              ) : null}
              {o.active_runs.length ? <RunsMini runs={o.active_runs} /> : null}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">
              Nothing is running and no work is queued.
              {o.recent_runs[0] ? ` The last execution ${o.recent_runs[0].ended_at ? `ended ${ago(o.recent_runs[0].ended_at)}` : `started ${ago(o.recent_runs[0].started_at)}`}.` : ""}
            </p>
          )}
        </Section>

        <Section
          title="Next steps"
          actions={
            <Button asChild size="sm" variant="outline">
              <Link to={o.plan ? `/projects/${pid}/plans/${o.plan.id}` : `/projects/${pid}/plans`}>
                <ListChecks /> {o.plan ? "Open plan" : o.draft_plans ? `${o.draft_plans} draft plan(s)` : "Start a plan"}
              </Link>
            </Button>
          }
        >
          {nextCount > 0 && <Toggle open={next} onChange={setNext}>Plan items and follow-ups ({nextCount})</Toggle>}
          {(!nextCount || next) && <NextSteps o={o} />}
        </Section>
      </div>

      {!!o.recent_runs.length && <div>
        <Toggle open={recent} onChange={setRecent}>Recent run details</Toggle>
        {recent && <RunsMini runs={o.recent_runs} />}
      </div>}
    </div>
  );
}

function NextSteps({ o }: { o: Overview }) {
  const pid = o.project.id;
  const empty = !o.next.length && !o.continuations.length && !o.ready_to_close.length;
  if (empty) {
    return (
      <p className="text-sm text-muted-foreground">
        {o.plan ? "No approved investigation is ready to run." : "No plan yet. Start one to propose and approve the next investigations."}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      {o.next.length ? (
        <div>
          <div className="mb-1 text-sm font-medium text-muted-foreground">From the approved plan</div>
          <div className="flex flex-col divide-y">
            {o.next.map((n) => (
              <div key={n.key} className="flex flex-wrap items-center gap-3 py-2">
                <div className="min-w-0 flex-1">
                  <div className="text-base font-medium" title={n.question}>{preview(n.title || n.question)}</div>
                  {!n.eligible && n.reasons.length ? <div className="text-sm text-amber-700 dark:text-amber-400">{n.reasons.join("; ")}</div> : null}
                </div>
                <span className="text-sm text-muted-foreground">cap {usd(n.max_usd)}</span>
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
        </div>
      ) : null}
      {o.continuations.length ? (
        <div>
          <div className="mb-1 text-sm font-medium text-muted-foreground">Follow-ups the programme recorded</div>
          <div className="flex flex-col divide-y">
            {o.continuations.map((c) => (
              <div key={c.investigation_id} className="flex flex-col gap-1 py-2">
                <Link to={`/projects/${pid}/investigations/${c.investigation_id}`} className="text-sm hover:underline">
                  <InvestigationName title={c.investigation_title} question={c.investigation_question} />
                </Link>
                {c.reason ? <ExpandText id={`follow-up:${c.investigation_id}`} text={c.reason} limit={140} /> : null}
                <div className="text-sm text-muted-foreground">
                  Suggested {c.times} time{c.times === 1 ? "" : "s"}, most recently {ago(c.at)}
                </div>
              </div>
            ))}
          </div>
        </div>
      ) : null}
      {o.ready_to_close.length ? (
        <div>
          <div className="mb-1 text-sm font-medium text-muted-foreground">Ready for a person to close</div>
          <ul className="flex flex-col gap-1 text-sm">
            {o.ready_to_close.map((c) => (
              <li key={c.investigation_id}>
                <Link to={`/projects/${pid}/investigations/${c.investigation_id}`} className="hover:underline">
                  <InvestigationName title={c.investigation_title} question={c.investigation_question} />
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/** What an older, command-line project shows differently, and why. Informational only. */
function ProjectNotices({ notices, pid }: { notices: Overview["notices"]; pid: string }) {
  const [open, setOpen] = useViewState<boolean>("history", false);
  const urgent = notices.filter((n) => n.code === "permissions_not_set");
  return (
    <div className="flex flex-col gap-2">
      {urgent.map((n) => (
        <Alert key={n.code} tone="warning" title="Source permissions for dashboard runs">
          {n.message}{" "}
          <Link className="font-medium underline" to={`/projects/${pid}/settings`}>
            Open configuration
          </Link>
        </Alert>
      ))}
      {notices.length > urgent.length && <Alert tone="info">
        <button type="button" className="flex w-full items-center justify-between text-left font-medium" aria-expanded={open} onClick={() => setOpen(!open)}>
          About this project's history ({notices.length - urgent.length})
          <span className="text-sm font-normal text-muted-foreground">{open ? "Hide" : "Show"}</span>
        </button>
        {open ? (
          <ul className="mt-2 flex list-disc flex-col gap-1.5 pl-5">
            {notices
              .filter((n) => n.code !== "permissions_not_set")
              .map((n) => (
                <li key={n.code}>{n.message}</li>
              ))}
          </ul>
        ) : null}
      </Alert>}
    </div>
  );
}

export function RunsMini({ runs }: { runs: Overview["recent_runs"] }) {
  if (!runs.length) return <Empty title="No runs" />;
  return (
    <div className="flex flex-col divide-y">
      {runs.map((r) => (
        <Link key={r.id} to={`/runs/${r.id}`} className="flex flex-wrap items-center gap-2 py-2 hover:bg-muted/40">
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm">{r.investigation_title || r.question || r.investigation || `Run ${r.id.slice(0, 8)}`}</div>
            <div className="text-sm text-muted-foreground">
              {r.kind} · started {ago(r.started_at)} · round {r.round}
            </div>
          </div>
          <RunStateBadge value={r.state} />
          {r.stop_reason ? <StopBadge value={r.stop_reason} /> : null}
          <span className="w-20 text-right text-sm tabular-nums text-muted-foreground">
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
              ["Installation acquisition permissions", `${c.acquisition_permissions} rule(s)`],
              ["Other project settings", c.other_settings.length ? c.other_settings.join(", ") : <Unavailable text="none" />],
              ["Created", when(c.project.created_at)],
            ]}
          />
        </Section>
        <PermissionsStatus
          p={c.permissions}
          draft={workspace.sources.permissions_file ?? null}
          onUse={(file) => setWorkspace({ ...workspace, sources: { ...workspace.sources, permissions_file: file } })}
        />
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

/** Which acquisition permissions this project's dashboard runs would apply. */
function PermissionsStatus({ p, draft, onUse }: { p: ProjectConfiguration["permissions"]; draft: string | null; onUse: (file: string) => void }) {
  const applies = !p.use_acquisition_permissions
    ? "None: the workspace turns acquisition permissions off (only permitted hosts are fetched)."
    : p.project_file
      ? p.project_file_error
        ? `The project's file, which cannot be used: ${p.project_file_error}.`
        : `The project's reviewed file (${p.project_file_rules} rules).`
      : `The installation's configured rules (${p.installation_rules}).`;
  return (
    <Section title="Acquisition permissions" description="Which reviewed source rules dashboard submissions for this project apply. Historical runs keep the rules of their own briefs.">
      <KV
        items={[
          ["Dashboard runs apply", applies],
          ["Installation rules", `${p.installation_rules} rule(s)`],
          ["Project file", p.project_file ? <span className="break-all font-mono text-xs">{p.project_file}</span> : <Unavailable text="not set" />],
          [
            "Recorded CLI brief",
            p.recorded_brief ? (
              <span className="flex flex-col gap-0.5">
                <span className="break-all font-mono text-xs">{p.recorded_brief}</span>
                {p.recorded_brief_file ? (
                  <span className="text-xs text-muted-foreground">
                    names <span className="break-all font-mono">{p.recorded_brief_file}</span>
                    {p.recorded_brief_rules !== null ? ` (${p.recorded_brief_rules} rules)` : " (unreadable)"}
                  </span>
                ) : (
                  <span className="text-xs text-muted-foreground">names no permissions file</span>
                )}
              </span>
            ) : (
              <Unavailable text="none" />
            ),
          ],
        ]}
      />
      {p.recorded_brief_file && p.recorded_brief_file !== draft ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={() => onUse(p.recorded_brief_file!)}>
            Use the brief's permissions file
          </Button>
          <span className="text-xs text-muted-foreground">Fills in the form; nothing changes until you save the workspace.</span>
        </div>
      ) : null}
    </Section>
  );
}

export function GoLink({ to, children }: { to: string; children: React.ReactNode }) {
  return (
    <Link to={to} className="inline-flex items-center gap-1 text-sm text-primary hover:underline">
      {children} <ArrowRight className="size-3" />
    </Link>
  );
}

