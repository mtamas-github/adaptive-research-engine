import * as React from "react";
import { Link, useParams } from "react-router-dom";
import { Ban, Eye, RotateCcw } from "lucide-react";
import { useQuery } from "@tanstack/react-query";
import { api, type JobOut, type RunDetail, type RunSummary } from "@/api/client";
import { useActiveRuns, useAllRuns, useCommand, useJobs, useModels, useProjectRuns, useRun } from "@/api/hooks";
import {
  AuthorityDialog,
  Confirm,
  CoverageBadge,
  CriterionBadge,
  Empty,
  errorText,
  JobBadge,
  KV,
  Markdown,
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
} from "@/components/common";
import {
  Alert,
  Badge,
  Button,
  Dialog,
  DialogContent,
  DialogHeader,
  Select,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
} from "@/components/ui";
import { countsOf, Distribution } from "@/components/charts";
import { ExpandText, useViewState } from "@/components/reading";
import { ago, duration, label, preview, short, usd, when } from "@/lib/utils";

/* ------------------------------------------------------------------ run tables */

export function RunsTable({ runs, showProject }: { runs: RunSummary[]; showProject?: boolean }) {
  if (!runs.length) return <Empty title="No runs" />;
  return (
    <Table>
      <THead>
        <TR>
          <TH>Run</TH>
          {showProject ? <TH>Project</TH> : null}
          <TH>Kind</TH>
          <TH>State</TH>
          <TH>Stop</TH>
          <TH>Coverage</TH>
          <TH>Round</TH>
          <TH>Active time</TH>
          <TH className="text-right">Recorded</TH>
          <TH>Started</TH>
        </TR>
      </THead>
      <TBody>
        {runs.map((r) => (
          <TR key={r.id}>
            <TD className="max-w-md">
              <Link to={`/runs/${r.id}`} className="line-clamp-2 hover:underline">
                {r.investigation_title || r.question || r.investigation || <span className="font-mono text-xs">{short(r.id)}</span>}
              </Link>
              <div className="font-mono text-[10px] text-muted-foreground">{short(r.id)}</div>
            </TD>
            {showProject ? (
              <TD className="max-w-[16rem] truncate text-xs">
                <Link to={`/projects/${r.project_id}`} className="hover:underline">
                  {r.project}
                </Link>
              </TD>
            ) : null}
            <TD>
              <Badge tone="outline">{r.kind}</Badge>
            </TD>
            <TD>
              <div className="flex flex-col items-start gap-1">
                <RunStateBadge value={r.state} />
                {r.job ? <JobBadge value={r.job.status} /> : null}
              </div>
            </TD>
            <TD>{r.stop_reason ? <StopBadge value={r.stop_reason} /> : <Unavailable text="—" />}</TD>
            <TD>{r.coverage ? <CoverageBadge value={r.coverage} /> : <Unavailable text="—" />}</TD>
            <TD className="tabular-nums">{r.round}</TD>
            <TD className="text-xs">{duration(r.active_seconds)}</TD>
            <TD className="text-right">
              <Money value={r.spend.total} />
            </TD>
            <TD className="whitespace-nowrap text-xs text-muted-foreground">{when(r.started_at)}</TD>
          </TR>
        ))}
      </TBody>
    </Table>
  );
}

export function JobsTable({ jobs, showProject }: { jobs: JobOut[]; showProject?: boolean }) {
  const notify = useNotify();
  const [target, setTarget] = React.useState<JobOut | null>(null);
  const cancel = useCommand((id: string) => api.post<JobOut>(`/jobs/${id}/cancel`));
  if (!jobs.length) return <Empty title="No dashboard jobs">Work submitted from the dashboard is queued here for the worker.</Empty>;
  return (
    <>
      <Table>
        <THead>
          <TR>
            <TH>Job</TH>
            {showProject ? <TH>Project</TH> : null}
            <TH>Kind</TH>
            <TH>State</TH>
            <TH>Cap</TH>
            <TH>Run</TH>
            <TH>Submitted</TH>
            <TH />
          </TR>
        </THead>
        <TBody>
          {jobs.map((j) => (
            <TR key={j.id}>
              <TD className="max-w-md">
                <div className="line-clamp-2 text-sm">{j.question || j.item_key || label(j.kind)}</div>
                <div className="font-mono text-[10px] text-muted-foreground">{short(j.id)}</div>
                {j.error ? <div className="text-[11px] text-red-700 dark:text-red-400">{j.error}</div> : null}
              </TD>
              {showProject ? (
                <TD className="max-w-[14rem] truncate text-xs">
                  <Link to={`/projects/${j.project_id}`} className="hover:underline">
                    {j.project ?? short(j.project_id)}
                  </Link>
                </TD>
              ) : null}
              <TD>
                <Badge tone="outline">{j.kind}</Badge>
              </TD>
              <TD>
                <div className="flex flex-col items-start gap-1">
                  <JobBadge value={j.status} />
                  {j.cancel_requested && ["queued", "running"].includes(j.status) ? <Badge tone="amber">cancel requested</Badge> : null}
                </div>
              </TD>
              <TD className="text-xs tabular-nums">{j.authority.max_usd ? usd(String(j.authority.max_usd)) : "—"}</TD>
              <TD>
                {j.run_id && j.started_at ? (
                  <Link to={`/runs/${j.run_id}`} className="font-mono text-xs text-primary hover:underline">
                    {short(j.run_id)}
                  </Link>
                ) : (
                  <Unavailable text="—" />
                )}
              </TD>
              <TD className="whitespace-nowrap text-xs text-muted-foreground">{ago(j.created_at)}</TD>
              <TD className="text-right">
                {["queued", "running", "paused"].includes(j.status) && !j.cancel_requested ? (
                  <Button size="sm" variant="outline" onClick={() => setTarget(j)}>
                    <Ban /> Cancel
                  </Button>
                ) : null}
              </TD>
            </TR>
          ))}
        </TBody>
      </Table>
      <Confirm
        open={!!target}
        onOpenChange={(o) => !o && setTarget(null)}
        title="Cancel this job?"
        description={
          target?.status === "running"
            ? "The run is cancelled through the engine's cancellation path. Calls already in flight are charged at their bounds; the worker stops before its next call."
            : "The job will not run. Nothing has been spent on it."
        }
        confirm="Cancel job"
        destructive
        busy={cancel.isPending}
        onConfirm={() =>
          target &&
          cancel.mutate(target.id, {
            onSuccess: () => {
              notify("success", "Cancellation recorded");
              setTarget(null);
            },
            onError: (e) => notify("error", errorText(e)),
          })
        }
      />
    </>
  );
}

export function ProjectRunsTab({ pid }: { pid: string }) {
  const runs = useProjectRuns(pid);
  const jobs = useJobs(pid);
  const [kind, setKind] = useViewState<string>("kind", "");
  return (
    <div className="flex flex-col gap-5">
      <Section title="Execution status" description="Based on the runs and dashboard jobs listed below.">
        <div className="grid gap-6 sm:grid-cols-2">
          <div className="space-y-2">
            <h3 className="font-medium">Runs {kind && `· ${label(kind)}`}</h3>
            <Query q={runs}>{(rows) => <Distribution name="Runs" counts={countsOf(rows.filter((r) => !kind || r.kind === kind).map((r) => r.state))} />}</Query>
          </div>
          <div className="space-y-2">
            <h3 className="font-medium">Dashboard jobs</h3>
            <Query q={jobs}>{(rows) => <Distribution name="Jobs" counts={countsOf(rows.map((j) => j.status))} />}</Query>
          </div>
        </div>
      </Section>
      <Section title="Dashboard jobs" description="Queued, running and finished submissions for the worker.">
        <Query q={jobs}>{(rows) => <JobsTable jobs={rows} />}</Query>
      </Section>
      <Section
        title="Run history"
        description="Every recorded execution, including CLI runs and historical runs."
        actions={
          <Select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Filter by kind">
            <option value="">All kinds</option>
            <option value="pipeline">Pipeline</option>
            <option value="child">Programme child</option>
            <option value="planning">Pre-planning</option>
            <option value="historical">Historical</option>
          </Select>
        }
      >
        <Query q={runs}>{(rows) => <RunsTable runs={rows.filter((r) => !kind || r.kind === kind)} />}</Query>
      </Section>
    </div>
  );
}

export function ActivityPage() {
  const active = useActiveRuns();
  const jobs = useJobs();
  const all = useAllRuns();
  return (
    <>
      <PageHeader
        title="Active work"
        description="Running and interrupted executions, the worker queue and recent runs across projects. Refreshes every few seconds while work is active."
      />
      <div className="flex flex-col gap-5">
        <Section title="Executions in progress">
          <Query q={active}>
            {(rows) => (rows.length ? <RunsTable runs={rows} showProject /> : <Empty title="Nothing is running" />)}
          </Query>
        </Section>
        <Section title="Worker jobs">
          <Query q={jobs}>{(rows) => <JobsTable jobs={rows} showProject />}</Query>
        </Section>
        <Section title="Recent runs">
          <Query q={all}>{(rows) => <RunsTable runs={rows.slice(0, 30)} showProject />}</Query>
        </Section>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ run detail */

export function RunPage() {
  const { rid = "" } = useParams();
  const q = useRun(rid);
  return <Query q={q} rows={8}>{(r) => <RunView r={r} />}</Query>;
}

function RunActions({ r }: { r: RunDetail }) {
  const notify = useNotify();
  const models = useModels();
  const [dialog, setDialog] = React.useState<null | "cancel" | "resume">(null);
  const cancel = useCommand(() => api.post(`/runs/${r.id}/cancel`));
  const resume = useCommand((body: object) => api.post<JobOut>(`/runs/${r.id}/resume`, body));
  const live = ["running", "waiting_on_child"].includes(r.state);
  const interrupted = r.state === "interrupted";
  const startedHere = r.jobs.length > 0;
  return (
    <>
      {live || interrupted ? (
        <Button size="sm" variant="destructive" onClick={() => setDialog("cancel")}>
          <Ban /> Cancel run
        </Button>
      ) : null}
      {interrupted ? (
        <Button size="sm" onClick={() => setDialog("resume")} disabled={!startedHere} title={startedHere ? undefined : "Started from the CLI"}>
          <RotateCcw /> Resume
        </Button>
      ) : null}
      <Confirm
        open={dialog === "cancel"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Cancel this run?"
        description="Cancellation goes through the engine's cancellation path: the run is marked cancelled, its investigation released, and unsettled calls are charged at their bounds."
        confirm="Cancel run"
        destructive
        busy={cancel.isPending}
        onConfirm={() =>
          cancel.mutate(undefined, {
            onSuccess: () => {
              notify("success", "Run cancelled");
              setDialog(null);
            },
            onError: (e) => notify("error", errorText(e)),
          })
        }
      />
      <AuthorityDialog
        open={dialog === "resume"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Resume this run"
        description="Continues the same run with the same brief, from its recorded state. The original cap applies; already recorded spend counts against it."
        cap={r.limits?.max_usd ? String(r.limits.max_usd) : null}
        models={models.data ?? []}
        busy={resume.isPending}
        error={resume.error ? errorText(resume.error) : null}
        confirm="Authorise and resume"
        onSubmit={(authority, key) =>
          resume.mutate(
            { authority, idempotency_key: key },
            {
              onSuccess: () => {
                notify("success", "Resume queued");
                setDialog(null);
              },
            },
          )
        }
      />
    </>
  );
}

function RunView({ r }: { r: RunDetail }) {
  const outcome = (r.outcome ?? {}) as Record<string, unknown>;
  const criteria = (outcome.criteria ?? {}) as Record<string, Record<string, unknown>>;
  const limits = (r.limits ?? {}) as Record<string, unknown>;
  const cap = limits.max_usd ? Number(limits.max_usd) : null;
  const spent = Number(r.spend.total);
  const name = r.investigation_title || preview(r.question || r.investigation || `Run ${short(r.id)}`);
  const interruptedHint = r.state === "interrupted" && !r.jobs.length;
  return (
    <>
      <PageHeader
        title={
          <span className="flex flex-col gap-1">
            <span>{name}</span>
            {r.question && r.question !== name && (
              <span className="max-w-[78ch] text-base font-normal tracking-normal text-muted-foreground">
                <ExpandText id="question" text={r.question} limit={140} />
              </span>
            )}
          </span>
        }
        crumbs={[
          { label: "Projects", to: "/" },
          { label: r.project, to: `/projects/${r.project_id}` },
          { label: "Run history", to: `/projects/${r.project_id}/runs` },
          { label: short(r.id) },
        ]}
        description={
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            <Badge tone="outline">{r.kind}</Badge>
            <RunStateBadge value={r.state} />
            {r.stop_reason ? <StopBadge value={r.stop_reason} /> : null}
            {r.coverage ? <CoverageBadge value={r.coverage} /> : null}
            {outcome.report ? <ReportBadge value={String(outcome.report)} /> : null}
            {r.owner_live ? <Badge tone="violet">driver live</Badge> : null}
          </div>
        }
        actions={<RunActions r={r} />}
      />
      {interruptedHint ? (
        <Alert tone="warning" title="Interrupted run started outside the dashboard" className="mb-4">
          Resume it with its original brief: <code>research-engine pipeline run BRIEF.yaml --run-id {r.id} --allow-paid</code>, or cancel it here.
        </Alert>
      ) : null}
      {outcome.review_reason ? (
        <Alert tone="error" title="Integrity review required" className="mb-4">
          {String(outcome.review_reason)}
        </Alert>
      ) : null}
      <div className="mb-5 grid grid-cols-2 gap-3 lg:grid-cols-5">
        <Stat
          label="Recorded spend"
          value={<Money value={r.spend.total} />}
          hint={
            <>
              reported {usd(r.spend.reported)} · estimated {usd(r.spend.estimated)}
              {cap ? (
                <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded bg-muted" title={`${Math.round((spent / cap) * 100)}% of cap`}>
                  <div className="h-full bg-primary" style={{ width: `${Math.min(100, (spent / cap) * 100)}%` }} />
                </div>
              ) : null}
            </>
          }
        />
        <Stat label="Cap" value={cap ? usd(cap) : <Unavailable />} hint="Hard ceiling from the frozen brief" />
        <Stat label="Round" value={r.round} hint={limits.max_rounds ? `of ${String(limits.max_rounds)}` : undefined} />
        <Stat
          label="Active time"
          value={duration(r.active_seconds)}
          hint={limits.max_active_seconds ? `limit ${duration(Number(limits.max_active_seconds))}` : undefined}
        />
        <Stat
          label="Model calls"
          value={Object.values(r.dispatches).reduce((a, b) => a + b, 0)}
          hint={Object.entries(r.dispatches)
            .map(([k, v]) => `${label(k)} ${v}`)
            .join(" · ")}
        />
      </div>
      <Tabs defaultValue="outcome">
        <TabsList>
          <TabsTrigger value="outcome">Outcome</TabsTrigger>
          <TabsTrigger value="plan">Research plan</TabsTrigger>
          <TabsTrigger value="dispatches">Model calls ({r.dispatches_detail.length})</TabsTrigger>
          <TabsTrigger value="searches">Searches ({r.searches.length})</TabsTrigger>
          <TabsTrigger value="events">Events ({r.events.length})</TabsTrigger>
          {r.children.length || r.current_child ? <TabsTrigger value="children">Children</TabsTrigger> : null}
          {Object.keys(r.files).length ? <TabsTrigger value="files">Report files</TabsTrigger> : null}
          {r.jobs.length ? <TabsTrigger value="jobs">Jobs ({r.jobs.length})</TabsTrigger> : null}
        </TabsList>
        <TabsContent value="outcome">
          <div className="grid gap-5 xl:grid-cols-[3fr_2fr]">
            <Section title="Criteria at end of run" description="As recorded in the run's outcome.">
              {Object.keys(criteria).length ? (
                <div className="flex flex-col divide-y">
                  {Object.entries(criteria).map(([cid, c]) => (
                    <div key={cid} className="flex flex-col gap-1 py-2">
                      <div className="flex items-start gap-2">
                        <span className="font-mono text-[11px] text-muted-foreground">{cid}</span>
                        <span className="min-w-0 flex-1 text-sm">{String(c.answer ?? "") || <Unavailable text="no answer recorded" />}</span>
                        <CriterionBadge value={String(c.status ?? "")} />
                      </div>
                      <div className="pl-8 text-[11px] text-muted-foreground">
                        {(c.evidence_ids as unknown[] | undefined)?.length ?? 0} evidence · {(c.gaps as unknown[] | undefined)?.length ?? 0} gap(s)
                        {c.search_value ? ` · further search value: ${label(String(c.search_value))}` : ""}
                        {c.stale ? " · stale" : ""}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <Empty title={r.state === "running" ? "Still running" : "No outcome recorded"} />
              )}
            </Section>
            <Section title="Execution">
              <KV
                items={[
                  ["Status", r.status],
                  ["Mode", r.mode],
                  ["Started", when(r.started_at)],
                  ["Ended", when(r.ended_at)],
                  ["Last activity", ago(r.last_activity)],
                  ["Driver", r.owner ? `${r.owner_live ? "live" : "expired"} · lease to ${when(r.owner_expires_at)}` : <Unavailable text="none" />],
                  ["Searches", String(outcome.searches ?? "—")],
                  ["Fetches", String(outcome.fetches ?? "—")],
                  ["Documents", String(outcome.documents ?? "—")],
                  ["Charged exposure", outcome.charged_exposure_usd ? usd(String(outcome.charged_exposure_usd)) : "—"],
                  [
                    "Programme",
                    r.programme_run ? (
                      <Link to={`/runs/${r.programme_run}`} className="font-mono text-xs text-primary hover:underline">
                        {short(r.programme_run)}
                      </Link>
                    ) : (
                      "—"
                    ),
                  ],
                  [
                    "Investigation",
                    r.investigation_id ? (
                      <Link to={`/projects/${r.project_id}/investigations/${r.investigation_id}`} className="text-primary hover:underline">
                        open
                      </Link>
                    ) : (
                      "—"
                    ),
                  ],
                  ["Brief fingerprint", <span className="font-mono text-[10px] break-all">{r.fingerprint || "—"}</span>],
                ]}
              />
            </Section>
          </div>
        </TabsContent>
        <TabsContent value="plan">
          <Section title="Gaps" description={r.plan ? `${r.plan.queued_searches} queued search(es)` : "No plan recorded"}>
            {r.plan?.gaps.length ? (
              <div className="flex flex-col divide-y">
                {r.plan.gaps.map((g) => (
                  <div key={g.id} className="flex items-start gap-2 py-2 text-sm">
                    <span className="font-mono text-[11px] text-muted-foreground">{g.id}</span>
                    <span className="flex-1">{g.text}</span>
                    <Badge tone={g.status === "open" ? "amber" : "neutral"}>{label(g.status)}</Badge>
                  </div>
                ))}
              </div>
            ) : (
              <Empty title="No gaps" />
            )}
          </Section>
        </TabsContent>
        <TabsContent value="dispatches">
          <DispatchTable r={r} />
        </TabsContent>
        <TabsContent value="searches">
          <Section title="Searches" description="Queries issued and the links selected from their results.">
            {r.searches.length ? (
              <div className="flex flex-col divide-y">
                {r.searches.map((s, i) => {
                  const d = s.details as Record<string, unknown>;
                  return (
                    <div key={i} className="flex flex-col gap-1 py-2">
                      <div className="text-sm">{String(d.query ?? "")}</div>
                      <div className="text-[11px] text-muted-foreground">
                        {when(s.at)} · {(d.selected as unknown[] | undefined)?.length ?? 0} selected · {String(d.known ?? 0)} known · {String(d.denied ?? 0)} denied
                      </div>
                      {(d.selected as string[] | undefined)?.map((u) => (
                        <a key={u} href={/^https?:/.test(u) ? u : undefined} target="_blank" rel="noopener noreferrer nofollow" className="truncate pl-3 text-[11px] text-primary hover:underline">
                          {u}
                        </a>
                      ))}
                    </div>
                  );
                })}
              </div>
            ) : (
              <Empty title="No searches recorded" />
            )}
          </Section>
        </TabsContent>
        <TabsContent value="events">
          <EventsTable r={r} />
        </TabsContent>
        <TabsContent value="children">
          <Section title="Programme children">
            {r.current_child ? (
              <Alert tone="info" className="mb-3">
                Waiting on child run {String((r.current_child as Record<string, unknown>).run_id ?? "")}
              </Alert>
            ) : null}
            <RunsTable runs={r.children} />
          </Section>
        </TabsContent>
        <TabsContent value="files">
          <Section title="Report files">
            <div className="flex flex-col gap-1.5">
              {Object.entries(r.files).map(([k, f]) => (
                <Link key={k} to={`/projects/${r.project_id}/documents?doc=${encodeURIComponent(`pipeline:${f}`)}`} className="text-sm text-primary hover:underline">
                  {label(k)} — {f}
                </Link>
              ))}
            </div>
          </Section>
        </TabsContent>
        <TabsContent value="jobs">
          <Section title="Dashboard jobs for this run">
            <JobsTable jobs={r.jobs} />
          </Section>
        </TabsContent>
      </Tabs>
    </>
  );
}

function DispatchTable({ r }: { r: RunDetail }) {
  const [agent, setAgent] = useViewState<string>("agent", "");
  const [open, setOpen] = React.useState<string | null>(null);
  const agents = Array.from(new Set(r.dispatches_detail.map((d) => d.agent))).sort();
  const rows = r.dispatches_detail.filter((d) => !agent || d.agent === agent);
  return (
    <Section
      title="Model calls"
      description="Each dispatch with its bound, recorded cost and validation result. Responses are untrusted model output."
      actions={
        <Select value={agent} onChange={(e) => setAgent(e.target.value)} aria-label="Filter by agent">
          <option value="">All agents</option>
          {agents.map((a) => (
            <option key={a}>{a}</option>
          ))}
        </Select>
      }
    >
      <Table>
        <THead>
          <TR>
            <TH>Agent</TH>
            <TH>Model</TH>
            <TH>Status</TH>
            <TH>Tokens in/out</TH>
            <TH className="text-right">Bound</TH>
            <TH className="text-right">Cost</TH>
            <TH>Usable</TH>
            <TH>At</TH>
            <TH />
          </TR>
        </THead>
        <TBody>
          {rows.map((d) => (
            <TR key={d.id}>
              <TD className="text-xs">{d.agent}</TD>
              <TD className="text-xs text-muted-foreground">{d.model ?? "—"}</TD>
              <TD>
                <Badge tone={d.status === "completed" ? "green" : d.status === "failed" ? "red" : "neutral"}>{d.status}</Badge>
                {d.retry_count ? <span className="ml-1 text-[10px] text-muted-foreground">retries {d.retry_count}</span> : null}
                {d.error ? <div className="max-w-xs truncate text-[10px] text-red-700" title={d.error}>{d.error}</div> : null}
              </TD>
              <TD className="text-xs tabular-nums">
                {d.input_tokens ?? "—"} / {d.output_tokens ?? "—"}
              </TD>
              <TD className="text-right text-xs">
                <Money value={d.bound_usd} />
              </TD>
              <TD className="text-right text-xs">
                <Money value={d.cost} />
                {d.cost_kind && d.cost_kind !== "reported" ? <div className="text-[10px] text-muted-foreground">{label(d.cost_kind)}</div> : null}
              </TD>
              <TD className="text-xs">
                {d.usable === null ? "—" : d.usable ? "yes" : "no"}
                {d.rejected.length ? <div className="text-[10px] text-muted-foreground">{d.rejected.length} rejected</div> : null}
              </TD>
              <TD className="whitespace-nowrap text-xs text-muted-foreground">{when(d.created_at)}</TD>
              <TD>
                {d.has_response ? (
                  <Button size="icon" variant="ghost" aria-label="View response" onClick={() => setOpen(d.id)}>
                    <Eye />
                  </Button>
                ) : null}
              </TD>
            </TR>
          ))}
        </TBody>
      </Table>
      <ResponseDialog id={open} onClose={() => setOpen(null)} />
    </Section>
  );
}

function ResponseDialog({ id, onClose }: { id: string | null; onClose: () => void }) {
  const q = useQuery({
    queryKey: ["dispatch", id],
    queryFn: () => api.get<{ id: string; text: string | null }>(`/dispatches/${id}/response`),
    enabled: !!id,
  });
  const [raw, setRaw] = React.useState(true);
  return (
    <Dialog open={!!id} onOpenChange={(o) => !o && onClose()}>
      <DialogContent wide>
        <DialogHeader title="Model response" description="Stored output of this dispatch. Untrusted text; shown without executing anything." />
        <div className="flex gap-2">
          <Button size="sm" variant={raw ? "secondary" : "ghost"} onClick={() => setRaw(true)}>
            Raw
          </Button>
          <Button size="sm" variant={!raw ? "secondary" : "ghost"} onClick={() => setRaw(false)}>
            Rendered
          </Button>
        </div>
        <Query q={q}>
          {(d) =>
            d.text ? (
              raw ? (
                <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap rounded-md bg-muted p-3 text-xs">{prettyJson(d.text)}</pre>
              ) : (
                <div className="max-h-[60vh] overflow-auto">
                  <Markdown>{d.text}</Markdown>
                </div>
              )
            ) : (
              <Empty title="No stored text" />
            )
          }
        </Query>
      </DialogContent>
    </Dialog>
  );
}

function prettyJson(text: string): string {
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function EventsTable({ r }: { r: RunDetail }) {
  const [kind, setKind] = useViewState<string>("kind", "");
  const kinds = Array.from(new Set(r.events.map((e) => e.event))).sort();
  const rows = r.events.filter((e) => !kind || e.event === kind);
  return (
    <Section
      title="Audit events"
      actions={
        <Select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Filter events">
          <option value="">All events</option>
          {kinds.map((k) => (
            <option key={k}>{k}</option>
          ))}
        </Select>
      }
    >
      <Table>
        <THead>
          <TR>
            <TH>At</TH>
            <TH>Event</TH>
            <TH>Actor</TH>
            <TH>Details</TH>
          </TR>
        </THead>
        <TBody>
          {rows.map((e, i) => (
            <TR key={i}>
              <TD className="whitespace-nowrap text-xs text-muted-foreground">{when(e.at)}</TD>
              <TD className="text-xs">{label(e.event)}</TD>
              <TD className="text-xs">{e.actor}</TD>
              <TD className="max-w-2xl">
                <EventDetails details={e.details as Record<string, unknown>} />
              </TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </Section>
  );
}

function EventDetails({ details }: { details: Record<string, unknown> }) {
  const shown = Object.entries(details).filter(([k]) => !["policy_hash", "identity", "criterion_keys"].includes(k));
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-[11px]">
      {shown.map(([k, v]) => (
        <span key={k} className="max-w-full truncate" title={typeof v === "string" ? v : JSON.stringify(v)}>
          <span className="text-muted-foreground">{label(k)}:</span> {typeof v === "string" ? v : JSON.stringify(v)}
        </span>
      ))}
    </div>
  );
}

