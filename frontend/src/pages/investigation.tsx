import * as React from "react";
import { Link, useParams } from "react-router-dom";
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type SortingState,
} from "@tanstack/react-table";
import { ArrowUpDown, FileText, Pencil, Play, RotateCcw } from "lucide-react";
import { api, type InvestigationDetail, type InvestigationSummary, type JobOut } from "@/api/client";
import { useCommand, useInvestigation, useInvestigations, useModels } from "@/api/hooks";
import {
  AuthorityDialog,
  Confirm,
  CoverageBadge,
  Empty,
  errorText,
  InvestigationName,
  invName,
  KV,
  LifecycleBadge,
  Markdown,
  Money,
  PageHeader,
  Query,
  ReportBadge,
  RunStateBadge,
  Section,
  StopBadge,
  Unavailable,
  useNotify,
} from "@/components/common";
import { Alert, Badge, Button, Field, Input, Table, TBody, TD, TH, THead, TR, Tabs, TabsContent, TabsList, TabsTrigger, Textarea } from "@/components/ui";
import { duration, label, usd, when } from "@/lib/utils";
import { countsOf, Distribution, investigationStage } from "@/components/charts";
import { CriteriaTable } from "@/components/assessments";
import { ExpandText, Toggle, useViewState } from "@/components/reading";
import { FindingRow, GapRow } from "@/components/records";
import { useDocument } from "@/api/hooks";

const column = createColumnHelper<InvestigationSummary>();

export function InvestigationsTab({ pid }: { pid: string }) {
  const q = useInvestigations(pid);
  const [sorting, setSorting] = React.useState<SortingState>([{ id: "created_at", desc: true }]);
  const columns = React.useMemo(
    () => [
      column.accessor((i) => invName(i), {
        id: "name",
        header: "Investigation",
        cell: (c) => {
          const i = c.row.original;
          return (
            <Link to={`/projects/${pid}/investigations/${i.id}`} className="group flex flex-col gap-0.5">
              <InvestigationName title={i.title} question={i.question} className="group-hover:underline" />
              <span className="text-sm text-muted-foreground">
                {i.criteria} criteria · {i.executions} execution{i.executions === 1 ? "" : "s"}
                {i.adopted_executions ? ` (${i.adopted_executions} adopted)` : ""} · {usd(i.spend_usd)} spent
              </span>
            </Link>
          );
        },
      }),
      column.accessor("role", { header: "Role", cell: (c) => (c.getValue() ? <Badge tone="outline">{c.getValue()}</Badge> : <Unavailable text="—" />) }),
      column.accessor("lifecycle", { header: "Lifecycle", cell: (c) => <LifecycleBadge value={c.getValue()} /> }),
      column.accessor("coverage", { header: "Coverage", cell: (c) => <CoverageBadge value={c.getValue()} /> }),
      column.display({
        id: "latest",
        header: "Latest execution",
        cell: (c) => {
          const r = c.row.original.latest_run;
          if (!r) return <Unavailable text="never run" />;
          return (
            <div className="flex flex-wrap gap-1">
              <RunStateBadge value={r.state} />
              {r.stop_reason ? <StopBadge value={r.stop_reason} /> : null}
            </div>
          );
        },
      }),
      column.accessor("created_at", { header: "Created", cell: (c) => <span className="text-sm text-muted-foreground">{when(c.getValue())}</span> }),
    ],
    [pid],
  );
  const table = useReactTable({
    data: q.data ?? [],
    columns,
    state: { sorting },
    onSortingChange: setSorting,
    getCoreRowModel: getCoreRowModel(),
    getSortedRowModel: getSortedRowModel(),
  });
  return (
    <Query q={q}>
      {(rows) =>
        rows.length ? (
          <Section
            title="Investigations"
            description="Lifecycle, research coverage and execution state are shown separately; none implies the others."
          >
            <div className="mb-6 grid gap-5 sm:grid-cols-2">
              <div className="space-y-2"><h3 className="font-medium">Lifecycle</h3><Distribution name="Investigations" counts={countsOf(rows.map(investigationStage))} /></div>
              <div className="space-y-2"><h3 className="font-medium">Coverage</h3><Distribution name="Investigations" counts={countsOf(rows.map((i) => i.coverage))} /></div>
            </div>
            <Table>
              <THead>
                {table.getHeaderGroups().map((hg) => (
                  <TR key={hg.id}>
                    {hg.headers.map((h) => (
                      <TH key={h.id}>
                        {h.column.getCanSort() ? (
                          <button className="inline-flex items-center gap-1" onClick={h.column.getToggleSortingHandler()}>
                            {flexRender(h.column.columnDef.header, h.getContext())}
                            <ArrowUpDown className="size-3 opacity-50" />
                          </button>
                        ) : (
                          flexRender(h.column.columnDef.header, h.getContext())
                        )}
                      </TH>
                    ))}
                  </TR>
                ))}
              </THead>
              <TBody>
                {table.getRowModel().rows.map((row) => (
                  <TR key={row.id}>
                    {row.getVisibleCells().map((cell) => (
                      <TD key={cell.id} className={cell.column.id === "name" ? "max-w-xl" : undefined}>
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </TD>
                    ))}
                  </TR>
                ))}
              </TBody>
            </Table>
          </Section>
        ) : (
          <Empty title="No investigations">Approve a plan and run an investigation, or run a brief from the CLI.</Empty>
        )
      }
    </Query>
  );
}

export function InvestigationPage() {
  const { pid = "", tid = "" } = useParams();
  const q = useInvestigation(tid);
  return <Query q={q} rows={8}>{(d) => <InvestigationView d={d} pid={pid} />}</Query>;
}

function InvestigationView({ d, pid }: { d: InvestigationDetail; pid: string }) {
  const latest = d.executions[0];
  const [tab, setTab] = useViewState<string>("tab", "criteria");
  const [showRun, setShowRun] = useViewState<boolean>("latest-run", false);
  const missingTab = (tab === "children" && !d.children.length) || (tab === "summary" && !d.programme_summary);
  return (
    <>
      <PageHeader
        title={<InvestigationTitle d={d} />}
        crumbs={[
          { label: "Projects", to: "/" },
          { label: "Project", to: `/projects/${pid}` },
          { label: "Investigations", to: `/projects/${pid}/investigations` },
        ]}
        description={
          <div className="mt-1 flex flex-wrap items-center gap-1.5">
            {d.role && <span className="mr-1 text-sm">{label(d.role)}</span>}
            <LifecycleBadge value={d.lifecycle} />
            <CoverageBadge value={d.coverage} />
            {latest ? <RunStateBadge value={latest.state} /> : <Badge>never run</Badge>}
            {latest && <Toggle open={showRun} onChange={setShowRun}>Latest run</Toggle>}
            {latest && showRun && (
              <span className="flex flex-wrap items-center gap-2 text-sm">
                <Link className="text-primary hover:underline" to={`/runs/${latest.id}`}>{when(latest.started_at)}</Link>
                {latest.stop_reason && <StopBadge value={latest.stop_reason} />}
                <ReportBadge value={latest.report} />
              </span>
            )}
            {d.ready_to_close ? <Badge tone="green">ready to close</Badge> : null}
            {d.blocked_reason ? <Badge tone="amber">blocked: {label(d.blocked_reason)}</Badge> : null}
          </div>
        }
        actions={<InvestigationActions d={d} />}
      />
      {d.proposal ? (
        <Alert tone="warning" title="Proposed investigation awaiting a decision" className="mb-4">
          {String((d.proposal as Record<string, unknown>).reason ?? "")}
          {(d.proposal as Record<string, unknown>).max_usd ? ` · proposed cap ${usd(String((d.proposal as Record<string, unknown>).max_usd))}` : ""}
        </Alert>
      ) : null}
      <Tabs value={missingTab ? "criteria" : tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="criteria">Criteria ({d.criteria.length})</TabsTrigger>
          <TabsTrigger value="gaps">Gaps and plan ({d.gaps.gaps.length})</TabsTrigger>
          <TabsTrigger value="findings">Findings ({d.findings.length})</TabsTrigger>
          <TabsTrigger value="executions">Executions ({d.executions.length})</TabsTrigger>
          {d.children.length ? <TabsTrigger value="children">Child investigations ({d.children.length})</TabsTrigger> : null}
          {d.programme_summary ? <TabsTrigger value="summary">Programme summary</TabsTrigger> : null}
          <TabsTrigger value="scope">Scope</TabsTrigger>
        </TabsList>
        <TabsContent value="criteria">
          <Section title="Criteria" description="Each criterion's latest assessment. Answers are model assessments of the verified evidence.">
            <CriteriaTable criteria={d.criteria} scope={d.id} />
          </Section>
        </TabsContent>
        <TabsContent value="gaps">
          <GapsView d={d} />
        </TabsContent>
        <TabsContent value="findings">
          <Section title="Findings" description="Claims with evidence recorded for this investigation.">
            {d.findings.length ? (
              <ul className="flex flex-col divide-y">
                {d.findings.map((f) => <FindingRow key={f.evidence_id} finding={f} />)}
              </ul>
            ) : (
              <Empty title="No findings" />
            )}
          </Section>
        </TabsContent>
        <TabsContent value="executions">
          <Section title="Executions" description="Each bounded run of this investigation. Runs never resume each other; a new run starts from what is recorded.">
            <Table>
              <THead>
                <TR>
                  <TH>Run</TH>
                  <TH>State</TH>
                  <TH>Stop</TH>
                  <TH>Coverage</TH>
                  <TH>Report</TH>
                  <TH>Rounds</TH>
                  <TH>Active time</TH>
                  <TH className="text-right">Recorded</TH>
                  <TH>Started</TH>
                </TR>
              </THead>
              <TBody>
                {d.executions.map((e) => (
                  <TR key={e.id}>
                    <TD>
                      <Link to={`/runs/${e.id}`} className="font-mono text-sm text-primary hover:underline">
                        {e.id.slice(0, 8)}
                      </Link>
                      <div className="flex items-center gap-1 text-sm text-muted-foreground">
                        {e.mode}
                        {e.adopted ? (
                          <Badge tone="outline" title="An earlier run adopted into this investigation by a programme brief">
                            adopted
                          </Badge>
                        ) : null}
                      </div>
                    </TD>
                    <TD>
                      <RunStateBadge value={e.state} />
                    </TD>
                    <TD>{e.stop_reason ? <StopBadge value={e.stop_reason} /> : <Unavailable text="—" />}</TD>
                    <TD>
                      <CoverageBadge value={e.coverage} />
                    </TD>
                    <TD>
                      <ReportBadge value={e.report} />
                    </TD>
                    <TD className="tabular-nums">{e.rounds}</TD>
                    <TD className="text-sm">{duration(e.active_seconds)}</TD>
                    <TD className="text-right">
                      <Money value={e.spend.total} />
                    </TD>
                    <TD className="text-sm text-muted-foreground">{when(e.started_at)}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
            {!d.executions.length ? <Empty title="Never executed" /> : null}
          </Section>
        </TabsContent>
        <TabsContent value="children">
          <Section title="Child investigations" description="Programme children are proposed by the programme and need a person's approval before they run.">
            <div className="flex flex-col divide-y">
              {d.children.map((c) => (
                <Link key={c.id} to={`/projects/${pid}/investigations/${c.id}`} className="flex flex-col gap-1 py-2 hover:bg-muted/40">
                  <InvestigationName title={c.title} question={c.question} className="text-sm" />
                  <span className="flex gap-1">
                    <LifecycleBadge value={c.lifecycle} />
                    <CoverageBadge value={c.coverage} />
                    {c.blocked_reason ? <Badge tone="amber">{label(c.blocked_reason)}</Badge> : null}
                  </span>
                </Link>
              ))}
            </div>
          </Section>
        </TabsContent>
        {d.programme_summary ? (
          <TabsContent value="summary">
            <ProgrammeSummary pid={pid} file={d.programme_summary} />
          </TabsContent>
        ) : null}
        <TabsContent value="scope">
          <Section title="Scope and authorisations">
            <KV
              items={[
                ["Jurisdiction", String((d.scope as Record<string, unknown>).jurisdiction ?? "—")],
                ["Languages", ((d.scope as Record<string, unknown>).languages as string[] | undefined)?.join(", ") ?? "—"],
                ["Attempts", d.attempts],
                ["Parent", d.parent_id ? <Link className="text-primary hover:underline" to={`/projects/${pid}/investigations/${d.parent_id}`}>{d.parent_id.slice(0, 8)}</Link> : "—"],
                [
                  "Authorisations",
                  d.authorisations.length ? (
                    <ul className="flex flex-col gap-0.5 text-sm">
                      {d.authorisations.map((a, i) => (
                        <li key={i}>
                          {usd(String(a.usd ?? ""))} · {String(a.source ?? "")} · {when(String(a.at ?? ""))}
                          {a.used ? " · used" : ""}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <Unavailable text="none" />
                  ),
                ],
              ]}
            />
          </Section>
        </TabsContent>
      </Tabs>
    </>
  );
}

/** The investigation's short title (editable by a person) above its full question. */
function InvestigationTitle({ d }: { d: InvestigationDetail }) {
  const notify = useNotify();
  const [editing, setEditing] = React.useState(false);
  const [value, setValue] = React.useState(d.title ?? "");
  const save = useCommand((title: string | null) => api.put<{ message: string }>(`/investigations/${d.id}/title`, { title }));
  const submit = (title: string | null) =>
    save.mutate(title, {
      onSuccess: (r) => {
        notify("success", r.message);
        setEditing(false);
      },
      onError: (e) => notify("error", errorText(e)),
    });
  return (
    <div className="flex flex-col gap-1.5">
      {editing ? (
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            submit(value.trim() || null);
          }}
        >
          <Input
            autoFocus
            aria-label="Short title"
            value={value}
            maxLength={120}
            placeholder="A short title, e.g. Affiliate and performance marketing"
            onChange={(e) => setValue(e.target.value)}
            className="h-8 max-w-md text-base"
          />
          <Button size="sm" type="submit" disabled={save.isPending}>
            Save
          </Button>
          <Button size="sm" type="button" variant="ghost" onClick={() => setEditing(false)}>
            Cancel
          </Button>
          {d.title_source === "set" ? (
            <Button size="sm" type="button" variant="ghost" onClick={() => submit(null)}>
              Clear title
            </Button>
          ) : null}
        </form>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <span>{invName(d)}</span>
          {d.title_source && d.title_source !== "set" ? (
            <Badge tone="outline" title={d.title_source === "plan" ? "Taken from the plan investigation" : "The question's opening sentence"}>
              {d.title_source === "plan" ? "from plan" : "derived"}
            </Badge>
          ) : null}
          <Button size="sm" variant="ghost" onClick={() => { setValue(d.title ?? ""); setEditing(true); }}>
            <Pencil /> {d.title ? "Rename" : "Add a short title"}
          </Button>
        </div>
      )}
      {invName(d) !== d.question && (
        <p className="max-w-[78ch] text-base font-normal tracking-normal text-muted-foreground">
          <ExpandText id="question" text={d.question} limit={140} />
        </p>
      )}
    </div>
  );
}

function ProgrammeSummary({ pid, file }: { pid: string; file: string }) {
  const doc = useDocument(pid, `pipeline:${file}`);
  return (
    <Section title="Programme summary" description="Generated after children complete. Inspect the cited evidence before relying on it.">
      <Query q={doc}>{(t) => <Markdown>{t.markdown}</Markdown>}</Query>
    </Section>
  );
}

function GapsView({ d }: { d: InvestigationDetail }) {
  const g = d.gaps;
  return (
    <div className="grid gap-5 xl:grid-cols-[3fr_2fr]">
      <Section title="Knowledge gaps" description={g.run_id ? `From run ${g.run_id.slice(0, 8)}'s research plan` : "No research plan recorded"}>
        {g.gaps.length ? (
          <ul className="divide-y">
            {g.gaps.map((gap) => <GapRow key={gap.id} scope={d.id} gap={gap} />)}
          </ul>
        ) : (
          <Empty title="No gaps recorded" />
        )}
      </Section>
      <Section title="Plan history" description={`${g.queued_searches} queued search(es) remaining`}>
        {g.log.length ? (
          <Table>
            <THead>
              <TR>
                <TH>Round</TH>
                <TH>Gaps</TH>
                <TH>Queries</TH>
                <TH>Links</TH>
                <TH>At</TH>
              </TR>
            </THead>
            <TBody>
              {g.log.map((l, i) => (
                <TR key={i}>
                  <TD>{String(l.round ?? "—")}</TD>
                  <TD>{String(l.gaps ?? "—")}</TD>
                  <TD>{String(l.queries ?? "—")}</TD>
                  <TD>{String(l.links ?? "—")}</TD>
                  <TD className="text-sm text-muted-foreground">{when(String(l.at ?? ""))}</TD>
                </TR>
              ))}
            </TBody>
          </Table>
        ) : (
          <Empty title="No planning rounds" />
        )}
      </Section>
    </div>
  );
}

function InvestigationActions({ d }: { d: InvestigationDetail }) {
  const notify = useNotify();
  const models = useModels();
  const [dialog, setDialog] = React.useState<null | "approve" | "authorise" | "block" | "close" | "reopen" | "defer" | "reject" | "continue">(null);
  const [usdValue, setUsd] = React.useState("1");
  const [reason, setReason] = React.useState("");
  const [limits, setLimits] = React.useState({ max_usd: "1", max_rounds: 3, max_active_seconds: 1800 });
  const act = useCommand((p: { action: string; body: object }) => api.post(`/investigations/${d.id}/actions/${p.action}`, p.body));
  const cont = useCommand((body: object) => api.post<JobOut>(`/investigations/${d.id}/continue`, body));
  const run = (action: string, body: object = {}) =>
    act.mutate(
      { action, body },
      {
        onSuccess: () => {
          notify("success", `Investigation ${label(action)}d`);
          setDialog(null);
        },
        onError: (e) => notify("error", errorText(e)),
      },
    );
  const lifecycle = d.lifecycle;
  return (
    <>
      {d.blocked_reason === "proposal" ? (
        <>
          <Button size="sm" onClick={() => setDialog("approve")}>
            Approve proposal
          </Button>
          <Button size="sm" variant="outline" onClick={() => setDialog("reject")}>
            Reject
          </Button>
        </>
      ) : null}
      {d.continuable && !["running", "completed", "cancelled"].includes(lifecycle) ? (
        <Button size="sm" onClick={() => setDialog("continue")}>
          <Play /> Run again
        </Button>
      ) : null}
      {lifecycle === "blocked" && d.blocked_reason !== "proposal" ? (
        <Button size="sm" variant="outline" onClick={() => setDialog("reopen")}>
          <RotateCcw /> Reopen
        </Button>
      ) : null}
      {["pending", "failed", "blocked"].includes(lifecycle) ? (
        <>
          {d.role === "child" ? (
            <Button size="sm" variant="outline" onClick={() => setDialog("authorise")}>
              Authorise amount
            </Button>
          ) : null}
          <Button size="sm" variant="outline" onClick={() => setDialog("close")}>
            Close
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setDialog("defer")}>
            Defer
          </Button>
        </>
      ) : null}
      {lifecycle === "deferred" ? (
        <Button size="sm" variant="outline" onClick={() => setDialog("reopen")}>
          <RotateCcw /> Reopen
        </Button>
      ) : null}
      {lifecycle === "pending" ? (
        <Button size="sm" variant="ghost" onClick={() => setDialog("block")}>
          Block
        </Button>
      ) : null}

      <Confirm
        open={dialog === "approve" || dialog === "authorise"}
        onOpenChange={(o) => !o && setDialog(null)}
        title={dialog === "approve" ? "Approve proposed investigation" : "Record an authorisation"}
        description="Records an amount this investigation may use in a later execution. It does not start any work and is not spending."
        confirm={dialog === "approve" ? "Approve" : "Authorise"}
        busy={act.isPending}
        onConfirm={() => run(dialog!, { usd: usdValue })}
      >
        <Field label="Amount (USD)">
          <Input type="number" min="0.01" step="0.01" value={usdValue} onChange={(e) => setUsd(e.target.value)} />
        </Field>
      </Confirm>
      <Confirm
        open={dialog === "block"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Block this investigation"
        description="A blocked investigation is not run until a person reopens it."
        confirm="Block"
        busy={act.isPending}
        onConfirm={() => run("block", { reason })}
      >
        <Field label="Reason">
          <Textarea value={reason} onChange={(e) => setReason(e.target.value)} />
        </Field>
      </Confirm>
      {(["close", "reopen", "defer", "reject"] as const).map((a) => (
        <Confirm
          key={a}
          open={dialog === a}
          onOpenChange={(o) => !o && setDialog(null)}
          title={`${label(a)[0].toUpperCase()}${label(a).slice(1)} investigation`}
          description={
            a === "close"
              ? "Closing records that a person considers this investigation done at its current coverage. Its evidence and history are kept."
              : a === "reject"
                ? "Rejecting a proposal records that it will not be investigated."
                : a === "defer"
                  ? "Deferred investigations are kept and can be reopened later."
                  : "Reopening makes the investigation eligible for a future execution."
          }
          confirm={label(a)}
          destructive={a === "reject"}
          busy={act.isPending}
          onConfirm={() => run(a)}
        />
      ))}
      <AuthorityDialog
        open={dialog === "continue"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Run this investigation again"
        description="A new bounded run of the same investigation (same objective, criteria and sources), starting from its recorded evidence and gaps. Queued for the worker."
        cap={limits.max_usd}
        models={models.data ?? []}
        busy={cont.isPending}
        error={cont.error ? errorText(cont.error) : null}
        onSubmit={(authority, key) =>
          cont.mutate(
            { authority, idempotency_key: key, limits },
            {
              onSuccess: () => {
                notify("success", "Execution queued");
                setDialog(null);
              },
            },
          )
        }
      >
        <div className="grid grid-cols-3 gap-3">
          <Field label="Cap (USD)">
            <Input type="number" min="0.01" step="0.01" value={limits.max_usd} onChange={(e) => setLimits({ ...limits, max_usd: e.target.value })} />
          </Field>
          <Field label="Rounds">
            <Input type="number" min="1" max="12" value={limits.max_rounds} onChange={(e) => setLimits({ ...limits, max_rounds: Number(e.target.value) })} />
          </Field>
          <Field label="Active minutes">
            <Input
              type="number"
              min="1"
              value={Math.round(limits.max_active_seconds / 60)}
              onChange={(e) => setLimits({ ...limits, max_active_seconds: Number(e.target.value) * 60 })}
            />
          </Field>
        </div>
      </AuthorityDialog>
    </>
  );
}

export function FileLink({ pid, file }: { pid: string; file: string }) {
  return (
    <Link to={`/projects/${pid}/documents?doc=${encodeURIComponent(`pipeline:${file}`)}`} className="inline-flex items-center gap-1 text-sm text-primary hover:underline">
      <FileText className="size-3" /> {file}
    </Link>
  );
}

