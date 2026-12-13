import * as React from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  CircleCheck,
  Copy,
  Download,
  ListPlus,
  Play,
  PlayCircle,
  Plus,
  Save,
  Sparkles,
  Trash2,
  XCircle,
} from "lucide-react";
import { api, downloadFile, type ItemState, type JobOut, type PlanContent, type PlanDetail, type PlanItem, type PlanSummary } from "@/api/client";
import { useCommand, useModels, usePlan, usePlans } from "@/api/hooks";
import {
  AuthorityDialog,
  Confirm,
  CoverageBadge,
  Empty,
  errorText,
  JobBadge,
  LifecycleBadge,
  PageHeader,
  PlanBadge,
  Query,
  RunStateBadge,
  Section,
  StopBadge,
  useNotify,
} from "@/components/common";
import { Alert, Badge, Button, Card, Field, Input, Select, Textarea } from "@/components/ui";
import { cn, label, short, usd, when } from "@/lib/utils";
import { PlanTree } from "@/components/plan-tree";
import { JobsTable } from "./runs";
import { lines } from "./projects";

/* ------------------------------------------------------------------ revisions */

export function PlansTab({ pid }: { pid: string }) {
  const plans = usePlans(pid);
  const navigate = useNavigate();
  const notify = useNotify();
  const create = useCommand((body: { based_on?: string | null }) => api.post<PlanSummary>(`/projects/${pid}/plans`, body));
  const start = (based_on?: string) =>
    create.mutate(
      { based_on: based_on ?? null },
      {
        onSuccess: (p) => navigate(`/projects/${pid}/plans/${p.id}`),
        onError: (e) => notify("error", errorText(e)),
      },
    );
  return (
    <Query q={plans}>
      {(rows) => {
        const approved = rows.find((p) => p.status === "approved");
        return (
          <div className="space-y-6">
            <Section
              title="Plan revisions"
              description="A plan is an editable proposal. Approving a revision records it; spending is only ever authorised per execution."
              actions={
                <Button size="sm" onClick={() => start(approved?.id)} disabled={create.isPending}>
                  <Plus /> {approved ? "New revision from approved plan" : "New plan draft"}
                </Button>
              }
            >
              {rows.length ? (
                <div className="flex flex-col divide-y">
                  {rows.map((p) => (
                    <Link key={p.id} to={`/projects/${pid}/plans/${p.id}`} className="flex flex-wrap items-center gap-3 py-2.5 hover:bg-muted/40">
                      <span className="w-24 font-medium">Revision {p.revision}</span>
                      <PlanBadge value={p.status} />
                      <span className="text-sm text-muted-foreground">
                        {p.investigations} investigation{p.investigations === 1 ? "" : "s"}
                      </span>
                      <span className="ml-auto text-xs text-muted-foreground">
                        {p.approved_at ? `approved ${when(p.approved_at)}` : `updated ${when(p.updated_at)}`}
                      </span>
                    </Link>
                  ))}
                </div>
              ) : (
                <Empty title="No plan yet">
                  Start a draft from the project objective. You can write investigations yourself or ask for a bounded AI pre-plan.
                </Empty>
              )}
            </Section>
            {rows.length > 0 && <PlanTree pid={pid} revisions={rows} />}
          </div>
        );
      }}
    </Query>
  );
}

/* ------------------------------------------------------------------ plan page */

export function PlanPage() {
  const { pid = "", planId = "" } = useParams();
  const plan = usePlan(planId);
  return <Query q={plan} rows={8}>{(p) => <PlanEditor key={`${p.id}-${p.version}`} plan={p} pid={pid} />}</Query>;
}

function newItem(content: PlanContent): PlanItem {
  let n = content.investigations.length + 1;
  while (content.investigations.some((i) => i.key === `investigation-${n}`)) n += 1;
  return {
    key: `investigation-${n}`,
    title: "",
    question: "",
    purpose: "",
    criteria: [{ id: "c1", text: "" }],
    coverage_target: "",
    jurisdiction: null,
    languages: null,
    exclusions: [],
    permitted_hosts: [],
    denied_hosts: [],
    known_urls: [],
    depends_on: [],
    expected_inputs: "",
    carry_forward: "",
    mode: "full",
    limits: { max_usd: "1", max_active_seconds: 1800, max_rounds: 3 },
    models: {},
    deliverable: "",
    rationale: "",
    assumptions: [],
    blockers: [],
    human_inquiry: [],
    status: "proposed",
  };
}

function PlanEditor({ plan, pid }: { plan: PlanDetail; pid: string }) {
  const notify = useNotify();
  const navigate = useNavigate();
  const models = useModels();
  const editable = plan.status === "draft";
  const [content, setContent] = React.useState<PlanContent>(plan.content);
  const [dialog, setDialog] = React.useState<null | "approve" | "discard" | "generate" | "execute">(null);
  const dirty = JSON.stringify(content) !== JSON.stringify(plan.content);
  const save = useCommand((body: object) => api.put<PlanDetail>(`/plans/${plan.id}`, body));
  const approve = useCommand(() => api.post<PlanDetail>(`/plans/${plan.id}/approve`));
  const discard = useCommand(() => api.post(`/plans/${plan.id}/discard`));
  const revise = useCommand(() => api.post<PlanSummary>(`/projects/${pid}/plans`, { based_on: plan.id }));
  const generate = useCommand((body: object) => api.post<JobOut>(`/plans/${plan.id}/generate`, body));
  const execute = useCommand((body: object) => api.post<JobOut>(`/plans/${plan.id}/execute`, body));
  const [genSelected, setGenSelected] = React.useState<string[]>([]);
  const [genInstructions, setGenInstructions] = React.useState("");
  const [genProfile, setGenProfile] = React.useState("");

  React.useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const blockers = plan.issues.filter((i) => i.level === "blocker");
  const warnings = plan.issues.filter((i) => i.level === "warning");
  const states = Object.fromEntries(plan.states.map((s) => [s.key, s]));
  const set = (patch: Partial<PlanContent>) => setContent((c) => ({ ...c, ...patch }));
  const setItem = (index: number, item: PlanItem) =>
    setContent((c) => ({ ...c, investigations: c.investigations.map((x, i) => (i === index ? item : x)) }));
  const move = (index: number, delta: number) =>
    setContent((c) => {
      const list = [...c.investigations];
      const [item] = list.splice(index, 1);
      list.splice(Math.max(0, Math.min(list.length, index + delta)), 0, item);
      return { ...c, investigations: list };
    });
  const activeJob = plan.jobs.find((j) => ["queued", "running"].includes(j.status));
  const sequence = plan.jobs.find((j) => j.kind === "sequence" && ["running", "paused"].includes(j.status));
  const caps = content.investigations
    .filter((i) => i.status === "approved" || i.status === "proposed")
    .reduce((a, i) => a + Number(i.limits.max_usd), 0);

  const doSave = () =>
    save.mutate(
      { content, version: plan.version },
      { onSuccess: () => notify("success", "Draft saved and validated"), onError: (e) => notify("error", errorText(e)) },
    );

  return (
    <>
      <PageHeader
        title={`Plan revision ${plan.revision}`}
        crumbs={[
          { label: "Projects", to: "/" },
          { label: "Project", to: `/projects/${pid}` },
          { label: "Plan", to: `/projects/${pid}/plans` },
          { label: `Revision ${plan.revision}` },
        ]}
        description={
          <div className="mt-1 flex flex-wrap items-center gap-2">
            <PlanBadge value={plan.status} />
            {plan.based_on ? <span className="text-xs">based on {short(plan.based_on)}</span> : null}
            {plan.approved_at ? <span className="text-xs">approved {when(plan.approved_at)}</span> : null}
            <span className="text-xs">
              {content.investigations.length} investigation(s) · caps total {usd(caps)}
              {content.envelope_usd ? ` · envelope ${usd(content.envelope_usd)}` : ""}
            </span>
            {dirty ? <Badge tone="amber">unsaved changes</Badge> : null}
          </div>
        }
        actions={
          editable ? (
            <>
              <Button size="sm" variant="outline" onClick={() => setDialog("generate")} disabled={!!activeJob || dirty}>
                <Sparkles /> AI pre-plan
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setDialog("discard")}>
                <Trash2 /> Discard
              </Button>
              <Button size="sm" variant="outline" onClick={doSave} disabled={!dirty || save.isPending}>
                <Save /> Save
              </Button>
              <Button size="sm" onClick={() => setDialog("approve")} disabled={dirty || blockers.length > 0}>
                <CircleCheck /> Approve plan
              </Button>
            </>
          ) : (
            <>
              <Button
                size="sm"
                variant="outline"
                onClick={() => revise.mutate(undefined, { onSuccess: (p) => navigate(`/projects/${pid}/plans/${p.id}`), onError: (e) => notify("error", errorText(e)) })}
              >
                <Copy /> New revision from this
              </Button>
              {plan.status === "approved" ? (
                <Button size="sm" onClick={() => setDialog("execute")} disabled={!!sequence}>
                  <PlayCircle /> Execute plan sequentially
                </Button>
              ) : null}
            </>
          )
        }
      />

      {activeJob ? (
        <Alert tone="info" className="mb-4" title={`${label(activeJob.kind)} job ${activeJob.status}`}>
          {activeJob.kind === "plan" ? "The pre-planning draft will be merged into this revision when the worker finishes." : activeJob.question ?? activeJob.item_key}
        </Alert>
      ) : null}
      {sequence ? (
        <SequenceBanner job={sequence} />
      ) : null}
      {editable && (blockers.length || warnings.length) ? (
        <div className="mb-4 flex flex-col gap-2">
          {blockers.length ? (
            <Alert tone="error" title={`${blockers.length} blocker(s) prevent approval`}>
              <ul className="list-disc pl-5">
                {blockers.map((b, i) => (
                  <li key={i}>
                    {b.item ? <span className="font-mono">{b.item}</span> : null} {b.field}: {b.message}
                  </li>
                ))}
              </ul>
            </Alert>
          ) : null}
          {warnings.length ? (
            <Alert tone="warning" title={`${warnings.length} warning(s)`}>
              <ul className="list-disc pl-5">
                {warnings.map((b, i) => (
                  <li key={i}>
                    {b.item ? <span className="font-mono">{b.item}</span> : null} {b.field}: {b.message}
                  </li>
                ))}
              </ul>
            </Alert>
          ) : null}
          {dirty ? <p className="text-xs text-muted-foreground">Validation reflects the last saved version. Save to re-validate.</p> : null}
        </div>
      ) : null}

      <div className="flex flex-col gap-5">
        <Section title="Research plan" description="Shared framing for every investigation in this revision.">
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="Objective" className="md:col-span-2">
              <Textarea rows={2} disabled={!editable} value={content.objective} onChange={(e) => set({ objective: e.target.value })} />
            </Field>
            <Field label="Approach" hint="How the investigations fit together.">
              <Textarea rows={3} disabled={!editable} value={content.approach} onChange={(e) => set({ approach: e.target.value })} />
            </Field>
            <Field label="Coverage" hint="What the plan covers and deliberately leaves out.">
              <Textarea rows={3} disabled={!editable} value={content.coverage} onChange={(e) => set({ coverage: e.target.value })} />
            </Field>
            <Field label="Constraints">
              <Textarea rows={2} disabled={!editable} value={content.constraints} onChange={(e) => set({ constraints: e.target.value })} />
            </Field>
            <Field label="Synthesis scope" hint="What a later consolidation should bring together.">
              <Textarea rows={2} disabled={!editable} value={content.synthesis_scope} onChange={(e) => set({ synthesis_scope: e.target.value })} />
            </Field>
            <Field label="Budget envelope (USD)" hint="Guidance for the plan; never authorises spending.">
              <Input
                type="number"
                min="0"
                step="0.01"
                disabled={!editable}
                value={content.envelope_usd ?? ""}
                onChange={(e) => set({ envelope_usd: e.target.value || null })}
              />
            </Field>
          </div>
        </Section>

        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold">Investigations</h2>
          {editable ? (
            <Button size="sm" variant="outline" onClick={() => set({ investigations: [...content.investigations, newItem(content)] })}>
              <ListPlus /> Add investigation
            </Button>
          ) : null}
        </div>
        {content.investigations.length ? (
          content.investigations.map((item, index) => (
            <ItemCard
              key={index}
              item={item}
              index={index}
              count={content.investigations.length}
              others={content.investigations.filter((_, i) => i !== index).map((i) => i.key)}
              editable={editable}
              state={states[item.key]}
              plan={plan}
              pid={pid}
              issues={plan.issues.filter((i) => i.item === item.key)}
              onChange={(it) => setItem(index, it)}
              onMove={(d) => move(index, d)}
              onRemove={() => set({ investigations: content.investigations.filter((_, i) => i !== index) })}
            />
          ))
        ) : (
          <Empty title="No investigations in this revision">
            {editable ? "Add one yourself, or ask for an AI pre-plan." : "This revision has no investigations."}
          </Empty>
        )}

        {plan.drafts.length ? (
          <Section title="AI pre-planning history" description="Each pre-planning call is a metered run. Concerns are the planner's, recorded for your review.">
            <div className="flex flex-col gap-3">
              {plan.drafts.map((d, i) => (
                <div key={i} className="rounded-md border p-3 text-sm">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    <span>{when(String(d.at ?? ""))}</span>
                    <span>{String(d.model ?? "")}</span>
                    {d.run_id ? (
                      <Link to={`/runs/${String(d.run_id)}`} className="text-primary hover:underline">
                        run {short(String(d.run_id))}
                      </Link>
                    ) : null}
                    {(d.selected as string[] | undefined)?.length ? <span>refined: {(d.selected as string[]).join(", ")}</span> : null}
                  </div>
                  {(d.concerns as string[] | undefined)?.length ? (
                    <ul className="mt-1 list-disc pl-5 text-xs">
                      {(d.concerns as string[]).map((c, j) => (
                        <li key={j}>{c}</li>
                      ))}
                    </ul>
                  ) : null}
                </div>
              ))}
            </div>
          </Section>
        ) : null}
        {plan.jobs.length ? (
          <Section title="Jobs for this plan">
            <JobsTable jobs={plan.jobs} />
          </Section>
        ) : null}
      </div>

      <Confirm
        open={dialog === "approve"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Approve this plan revision"
        description="Approval records this revision as the plan (any previously approved revision is superseded) and marks proposed investigations approved. It does not start any research and does not authorise spending."
        confirm="Approve plan"
        busy={approve.isPending}
        onConfirm={() =>
          approve.mutate(undefined, {
            onSuccess: () => {
              notify("success", "Plan approved");
              setDialog(null);
            },
            onError: (e) => notify("error", errorText(e)),
          })
        }
      >
        {warnings.length ? <Alert tone="warning">{warnings.length} warning(s) remain; review them before approving.</Alert> : null}
      </Confirm>
      <Confirm
        open={dialog === "discard"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Discard this draft"
        description="The draft is kept for the record but can no longer be edited or approved."
        confirm="Discard draft"
        destructive
        busy={discard.isPending}
        onConfirm={() =>
          discard.mutate(undefined, {
            onSuccess: () => navigate(`/projects/${pid}/plans`),
            onError: (e) => notify("error", errorText(e)),
          })
        }
      />
      <AuthorityDialog
        open={dialog === "generate"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="AI pre-planning"
        description="A bounded planning call proposes investigations from the project objective and what is already recorded. It never researches, never produces findings and never approves anything; you edit the result. Runs in the worker."
        cap="0.50"
        capEditable
        capLabel="Pre-planning cap (USD, at most $5)"
        models={(models.data ?? []).filter((m) => !genProfile || m.name === genProfile)}
        busy={generate.isPending}
        error={generate.error ? errorText(generate.error) : null}
        confirm="Authorise and draft"
        onSubmit={(authority, key) =>
          generate.mutate(
            { authority, idempotency_key: key, selected: genSelected, instructions: genInstructions, profile: genProfile || null },
            {
              onSuccess: () => {
                notify("success", "Pre-planning queued");
                setDialog(null);
              },
            },
          )
        }
      >
        <Field label="Model profile">
          <Select value={genProfile} onChange={(e) => setGenProfile(e.target.value)}>
            <option value="">Configured default</option>
            {models.data?.map((m) => (
              <option key={m.name} value={m.name}>
                {m.name} ({m.model})
              </option>
            ))}
          </Select>
        </Field>
        {content.investigations.length ? (
          <Field label="Refine only these investigations (optional)" hint="Leave all unticked to draft the whole plan.">
            <div className="flex flex-wrap gap-3 text-sm">
              {content.investigations.map((i) => (
                <label key={i.key} className="flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={genSelected.includes(i.key)}
                    onChange={(e) => setGenSelected((s) => (e.target.checked ? [...s, i.key] : s.filter((x) => x !== i.key)))}
                  />
                  <span className="font-mono text-xs">{i.key}</span>
                </label>
              ))}
            </div>
          </Field>
        ) : null}
        <Field label="Instructions for the planner (optional)">
          <Textarea rows={2} value={genInstructions} maxLength={2000} onChange={(e) => setGenInstructions(e.target.value)} />
        </Field>
      </AuthorityDialog>
      <AuthorityDialog
        open={dialog === "execute"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Execute approved plan sequentially"
        description="Runs eligible approved investigations one at a time, in plan order, each within its own cap. It pauses on any failure, cancellation, interruption or when the next cap would exceed the aggregate cap you set here, and never retries."
        cap={String(caps.toFixed(2))}
        capEditable
        capLabel="Aggregate cap for this plan execution (USD)"
        models={models.data ?? []}
        busy={execute.isPending}
        error={execute.error ? errorText(execute.error) : null}
        confirm="Authorise plan execution"
        onSubmit={(authority, key) =>
          execute.mutate(
            { authority, idempotency_key: key },
            {
              onSuccess: () => {
                notify("success", "Plan execution started");
                setDialog(null);
              },
            },
          )
        }
      />
    </>
  );
}

function SequenceBanner({ job }: { job: JobOut }) {
  const notify = useNotify();
  const models = useModels();
  const [open, setOpen] = React.useState(false);
  const cont = useCommand((body: object) => api.post<JobOut>(`/jobs/${job.id}/continue`, body));
  const result = job.result as Record<string, unknown>;
  return (
    <Alert tone={job.status === "paused" ? "warning" : "info"} className="mb-4" title={`Plan execution ${job.status}`}>
      <div className="flex flex-wrap items-center gap-3">
        <span>
          committed {usd(String(result.committed_usd ?? "0"))} of {usd(String(job.authority.max_usd ?? ""))} · started{" "}
          {((result.started as string[] | undefined) ?? []).join(", ") || "none yet"}
          {job.error ? ` · ${job.error}` : ""}
        </span>
        {job.status === "paused" ? (
          <Button size="sm" onClick={() => setOpen(true)}>
            <Play /> Continue
          </Button>
        ) : null}
      </div>
      <AuthorityDialog
        open={open}
        onOpenChange={setOpen}
        title="Continue plan execution"
        description="Fresh authority is required to continue. The aggregate cap may be raised but never below what is already committed."
        cap={String(job.authority.max_usd ?? "")}
        capEditable
        capLabel="Aggregate cap (USD)"
        models={models.data ?? []}
        busy={cont.isPending}
        error={cont.error ? errorText(cont.error) : null}
        confirm="Authorise and continue"
        onSubmit={(authority) =>
          cont.mutate(
            { authority, idempotency_key: `continue-${job.id}-${Date.now()}` },
            {
              onSuccess: () => {
                notify("success", "Plan execution continued");
                setOpen(false);
              },
            },
          )
        }
      />
    </Alert>
  );
}

/* ------------------------------------------------------------------ one investigation */

function ListField({
  label: text,
  value,
  onChange,
  disabled,
  hint,
}: {
  label: string;
  value: string[];
  onChange: (v: string[]) => void;
  disabled: boolean;
  hint?: string;
}) {
  const [raw, setRaw] = React.useState(value.join("\n"));
  React.useEffect(() => {
    if (lines(raw).join("\n") !== value.join("\n")) setRaw(value.join("\n"));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  return (
    <Field label={text} hint={hint ?? "One per line."}>
      <Textarea
        rows={2}
        disabled={disabled}
        value={raw}
        onChange={(e) => {
          setRaw(e.target.value);
          onChange(e.target.value.split("\n").map((s) => s.trim()).filter(Boolean));
        }}
      />
    </Field>
  );
}

function ItemCard({
  item,
  index,
  count,
  others,
  editable,
  state,
  plan,
  pid,
  issues,
  onChange,
  onMove,
  onRemove,
}: {
  item: PlanItem;
  index: number;
  count: number;
  others: string[];
  editable: boolean;
  state?: ItemState;
  plan: PlanDetail;
  pid: string;
  issues: PlanDetail["issues"];
  onChange: (i: PlanItem) => void;
  onMove: (delta: number) => void;
  onRemove: () => void;
}) {
  const [open, setOpen] = React.useState(editable && !item.question);
  const set = (patch: Partial<PlanItem>) => onChange({ ...item, ...patch });
  const blockers = issues.filter((i) => i.level === "blocker").length;
  return (
    <Card className={cn(item.status === "rejected" || item.status === "deferred" ? "opacity-70" : undefined)}>
      <div className="flex flex-wrap items-start gap-3 p-4">
        <div className="flex size-7 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold">{index + 1}</div>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">{item.title || <span className="text-muted-foreground">Untitled investigation</span>}</span>
            <span className="font-mono text-[11px] text-muted-foreground">{item.key}</span>
            <PlanBadge value={item.status} />
            {blockers ? (
              <Badge tone="red">
                <AlertTriangle className="size-3" /> {blockers} blocker(s)
              </Badge>
            ) : null}
          </div>
          <p className="mt-1 line-clamp-2 text-sm text-muted-foreground">{item.question || "No question yet."}</p>
          <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span>{item.criteria.length} criteria</span>
            <span>· cap {usd(item.limits.max_usd)}</span>
            <span>· {item.limits.max_rounds} rounds</span>
            {item.depends_on.length ? <span>· after {item.depends_on.join(", ")}</span> : null}
            {item.mode !== "full" ? <Badge tone="outline">{label(item.mode)}</Badge> : null}
          </div>
          {state ? <ItemStateRow state={state} pid={pid} /> : null}
        </div>
        <div className="flex flex-wrap items-center gap-1">
          {!editable && state ? <ItemCommands item={item} state={state} plan={plan} /> : null}
          <Button
            size="icon"
            variant="ghost"
            aria-label="Export as a CLI brief (YAML)"
            title="Export as a CLI brief (YAML)"
            onClick={() => downloadFile(`/plans/${plan.id}/briefs/${item.key}`, `brief-${item.key}.yaml`).catch(() => undefined)}
          >
            <Download />
          </Button>
          {editable ? (
            <>
              <Button size="icon" variant="ghost" aria-label="Move up" disabled={index === 0} onClick={() => onMove(-1)}>
                <ChevronUp />
              </Button>
              <Button size="icon" variant="ghost" aria-label="Move down" disabled={index === count - 1} onClick={() => onMove(1)}>
                <ChevronDown />
              </Button>
            </>
          ) : null}
          <Button size="sm" variant="outline" onClick={() => setOpen((o) => !o)}>
            {open ? "Collapse" : editable ? "Edit" : "Details"}
          </Button>
        </div>
      </div>
      {open ? (
        <div className="grid gap-4 border-t p-4 md:grid-cols-2">
          {issues.length ? (
            <div className="md:col-span-2">
              {issues.map((i, n) => (
                <div key={n} className={cn("text-xs", i.level === "blocker" ? "text-red-700 dark:text-red-400" : "text-amber-700 dark:text-amber-400")}>
                  {i.level}: {i.field} — {i.message}
                </div>
              ))}
            </div>
          ) : null}
          <Field label="Title">
            <Input disabled={!editable} value={item.title} onChange={(e) => set({ title: e.target.value })} />
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Key" hint="Stable identifier: lowercase, digits, hyphens.">
              <Input disabled={!editable} value={item.key} onChange={(e) => set({ key: e.target.value.toLowerCase() })} />
            </Field>
            <Field label="Status">
              <Select disabled={!editable} value={item.status} onChange={(e) => set({ status: e.target.value as PlanItem["status"] })}>
                <option value="proposed">Proposed</option>
                <option value="approved">Approved</option>
                <option value="deferred">Deferred</option>
                <option value="rejected">Rejected</option>
              </Select>
            </Field>
          </div>
          <Field label="Research question" className="md:col-span-2" hint="A bounded, factual question. Changing it creates a different investigation identity.">
            <Textarea rows={3} disabled={!editable} value={item.question} onChange={(e) => set({ question: e.target.value })} />
          </Field>
          <Field label="Purpose">
            <Textarea rows={2} disabled={!editable} value={item.purpose} onChange={(e) => set({ purpose: e.target.value })} />
          </Field>
          <Field label="Coverage target" hint="What 'sufficient' means for this investigation.">
            <Textarea rows={2} disabled={!editable} value={item.coverage_target} onChange={(e) => set({ coverage_target: e.target.value })} />
          </Field>
          <div className="md:col-span-2">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="text-xs font-medium">Criteria</span>
              {editable ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    let n = item.criteria.length + 1;
                    while (item.criteria.some((c) => c.id === `c${n}`)) n += 1;
                    set({ criteria: [...item.criteria, { id: `c${n}`, text: "" }] });
                  }}
                >
                  <Plus /> Criterion
                </Button>
              ) : null}
            </div>
            <div className="flex flex-col gap-2">
              {item.criteria.map((c, ci) => (
                <div key={ci} className="flex items-start gap-2">
                  <Input
                    className="w-16 font-mono text-xs"
                    disabled={!editable}
                    value={c.id}
                    aria-label="Criterion id"
                    onChange={(e) => set({ criteria: item.criteria.map((x, j) => (j === ci ? { ...x, id: e.target.value } : x)) })}
                  />
                  <Textarea
                    rows={2}
                    className="flex-1"
                    disabled={!editable}
                    value={c.text}
                    aria-label="Criterion"
                    onChange={(e) => set({ criteria: item.criteria.map((x, j) => (j === ci ? { ...x, text: e.target.value } : x)) })}
                  />
                  {editable ? (
                    <Button size="icon" variant="ghost" aria-label="Remove criterion" onClick={() => set({ criteria: item.criteria.filter((_, j) => j !== ci) })}>
                      <XCircle />
                    </Button>
                  ) : null}
                </div>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-3 gap-3 md:col-span-2">
            <Field label="Cap (USD)">
              <Input
                type="number"
                min="0.01"
                step="0.01"
                disabled={!editable}
                value={item.limits.max_usd}
                onChange={(e) => set({ limits: { ...item.limits, max_usd: e.target.value } })}
              />
            </Field>
            <Field label="Rounds">
              <Input
                type="number"
                min="1"
                max="12"
                disabled={!editable}
                value={item.limits.max_rounds}
                onChange={(e) => set({ limits: { ...item.limits, max_rounds: Number(e.target.value) } })}
              />
            </Field>
            <Field label="Active minutes">
              <Input
                type="number"
                min="1"
                disabled={!editable}
                value={Math.round((item.limits.max_active_seconds ?? 1800) / 60)}
                onChange={(e) => set({ limits: { ...item.limits, max_active_seconds: Number(e.target.value) * 60 } })}
              />
            </Field>
          </div>
          <Field label="Depends on" hint="Prerequisites that must be met (sufficient coverage or accepted) before this can run.">
            <div className="flex flex-wrap gap-3 text-sm">
              {others.length ? (
                others.map((k) => (
                  <label key={k} className="flex items-center gap-1.5">
                    <input
                      type="checkbox"
                      disabled={!editable}
                      checked={item.depends_on.includes(k)}
                      onChange={(e) => set({ depends_on: e.target.checked ? [...item.depends_on, k] : item.depends_on.filter((x) => x !== k) })}
                    />
                    <span className="font-mono text-xs">{k}</span>
                  </label>
                ))
              ) : (
                <span className="text-xs text-muted-foreground">No other investigations</span>
              )}
            </div>
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field label="Mode">
              <Select disabled={!editable} value={item.mode} onChange={(e) => set({ mode: e.target.value as PlanItem["mode"] })}>
                <option value="full">Full research</option>
                <option value="retained_only">Retained evidence only</option>
                <option value="synthesis_only">Synthesis only</option>
              </Select>
            </Field>
            <Field label="Jurisdiction" hint="Blank uses the project's.">
              <Input disabled={!editable} value={item.jurisdiction ?? ""} onChange={(e) => set({ jurisdiction: e.target.value || null })} />
            </Field>
          </div>
          <Field label="Expected inputs" hint="What this investigation relies on from earlier ones.">
            <Textarea rows={2} disabled={!editable} value={item.expected_inputs} onChange={(e) => set({ expected_inputs: e.target.value })} />
          </Field>
          <Field label="Carry forward" hint="What later investigations should take from this one.">
            <Textarea rows={2} disabled={!editable} value={item.carry_forward} onChange={(e) => set({ carry_forward: e.target.value })} />
          </Field>
          <Field label="Deliverable">
            <Textarea rows={2} disabled={!editable} value={item.deliverable} onChange={(e) => set({ deliverable: e.target.value })} />
          </Field>
          <Field label="Rationale">
            <Textarea rows={2} disabled={!editable} value={item.rationale} onChange={(e) => set({ rationale: e.target.value })} />
          </Field>
          <ListField label="Exclusions" disabled={!editable} value={item.exclusions} onChange={(v) => set({ exclusions: v })} />
          <ListField label="Known URLs" disabled={!editable} value={item.known_urls} onChange={(v) => set({ known_urls: v })} hint="Starting points; still subject to permissions and robots.txt." />
          <ListField
            label="Permitted hosts (narrowing)"
            disabled={!editable}
            value={item.permitted_hosts}
            onChange={(v) => set({ permitted_hosts: v })}
            hint="Must stay within the project's permitted hosts."
          />
          <ListField label="Denied hosts" disabled={!editable} value={item.denied_hosts} onChange={(v) => set({ denied_hosts: v })} />
          <ListField label="Assumptions" disabled={!editable} value={item.assumptions} onChange={(v) => set({ assumptions: v })} />
          <ListField label="Known blockers" disabled={!editable} value={item.blockers} onChange={(v) => set({ blockers: v })} />
          <ListField
            label="Questions needing direct human inquiry"
            disabled={!editable}
            value={item.human_inquiry}
            onChange={(v) => set({ human_inquiry: v })}
            hint="Facts unlikely to be public; recorded, never researched."
          />
          {editable ? (
            <div className="flex justify-end md:col-span-2">
              <Button size="sm" variant="ghost" onClick={onRemove}>
                <Trash2 /> Remove investigation
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
    </Card>
  );
}

function ItemStateRow({ state, pid }: { state: ItemState; pid: string }) {
  const run = state.latest_run as Record<string, unknown> | null;
  const job = state.job as Record<string, unknown> | null;
  return (
    <div className="mt-2 flex flex-wrap items-center gap-1.5">
      {state.investigation_id ? (
        <Link to={`/projects/${pid}/investigations/${state.investigation_id}`} className="text-xs text-primary hover:underline">
          investigation
        </Link>
      ) : (
        <Badge>not started</Badge>
      )}
      {state.lifecycle ? <LifecycleBadge value={state.lifecycle} /> : null}
      <CoverageBadge value={state.coverage} />
      {run ? <RunStateBadge value={String(run.state ?? run.status ?? "")} /> : null}
      {run?.stop_reason ? <StopBadge value={String(run.stop_reason)} /> : null}
      {job ? <JobBadge value={String(job.status ?? "")} /> : null}
      {state.accepted ? (
        <Badge tone="green">
          <Check className="size-3" /> accepted as prerequisite
        </Badge>
      ) : null}
      {state.unmet_prerequisites.length ? <Badge tone="amber">waiting on {state.unmet_prerequisites.join(", ")}</Badge> : null}
      {!state.eligible && state.reasons.length ? <span className="text-[11px] text-muted-foreground">{state.reasons.join("; ")}</span> : null}
    </div>
  );
}

function ItemCommands({ item, state, plan }: { item: PlanItem; state: ItemState; plan: PlanDetail }) {
  const notify = useNotify();
  const models = useModels();
  const [dialog, setDialog] = React.useState<null | "run" | "accept">(null);
  const [note, setNote] = React.useState("");
  const run = useCommand((body: object) => api.post<JobOut>(`/plans/${plan.id}/items/${item.key}/run`, body));
  const accept = useCommand((body: object) => api.post(`/plans/${plan.id}/items/${item.key}/accept`, body));
  const showAccept = plan.status === "approved" && !state.accepted && !state.met && state.investigation_id;
  return (
    <>
      {state.eligible ? (
        <Button size="sm" onClick={() => setDialog("run")}>
          <Play /> Run
        </Button>
      ) : null}
      {showAccept ? (
        <Button size="sm" variant="outline" onClick={() => setDialog("accept")} title="Let dependent investigations proceed at current coverage">
          Accept
        </Button>
      ) : null}
      <AuthorityDialog
        open={dialog === "run"}
        onOpenChange={(o) => !o && setDialog(null)}
        title={`Run “${item.title || item.key}”`}
        description="Queues one bounded execution of this approved investigation with its frozen brief. The worker runs it; you can follow and cancel it live."
        cap={item.limits.max_usd}
        models={models.data ?? []}
        busy={run.isPending}
        error={run.error ? errorText(run.error) : null}
        onSubmit={(authority, key) =>
          run.mutate(
            { authority, idempotency_key: key },
            {
              onSuccess: () => {
                notify("success", "Execution queued");
                setDialog(null);
              },
            },
          )
        }
      >
        <div className="text-xs text-muted-foreground">
          {item.criteria.length} criteria · {item.limits.max_rounds} rounds · {Math.round(item.limits.max_active_seconds / 60)} active minutes
        </div>
      </AuthorityDialog>
      <Confirm
        open={dialog === "accept"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Accept as prerequisite"
        description={`Records that you accept “${item.title || item.key}” at its current coverage (${label(state.coverage)}) so that investigations depending on it can run. Its coverage is not changed.`}
        confirm="Accept"
        busy={accept.isPending}
        onConfirm={() =>
          accept.mutate(
            { note },
            {
              onSuccess: () => {
                notify("success", "Prerequisite accepted");
                setDialog(null);
              },
              onError: (e) => notify("error", errorText(e)),
            },
          )
        }
      >
        <Field label="Note (optional)">
          <Textarea value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
      </Confirm>
    </>
  );
}
