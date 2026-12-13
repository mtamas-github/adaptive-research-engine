import { Link } from "react-router-dom";
import {
  ArrowRight, CalendarDays, ChartColumn, CheckCheck, ClipboardList, FileStack, FileText,
  Layers, Search, ShieldCheck, Target, type LucideIcon,
} from "lucide-react";
import type { Overview, ProjectMetrics } from "@/api/client";
import { useProjectMetrics } from "@/api/hooks";
import { answered, cn, label, preview, usd, when } from "@/lib/utils";
import { overviewAssessments } from "./assessments";
import { Bars, countRows, countsOf, Distribution, investigationStage } from "./charts";
import { invName, Section } from "./common";
import { growth } from "./growth";
import { Toggle, useViewState } from "./reading";
import { GapRow } from "./records";
import { Select } from "./ui";

type Measure = [name: string, value: number | string | undefined, icon: LucideIcon, path: string];

function Measures({ base, items, stages = false }: { base: string; items: Measure[]; stages?: boolean }) {
  return (
    <ol className={cn("grid gap-3", stages
      ? "grid-cols-2 @xs:grid-cols-4 @[35rem]:grid-cols-7 @[35rem]:gap-4"
      : "grid-cols-2 @xl:grid-cols-3 @[66rem]:grid-cols-6")}>
      {items.map(([name, value, Icon, path], index) => (
        <li key={name} className="relative min-w-0">
          <Link to={base + path} aria-label={`${name} ${value?.toLocaleString() ?? "unavailable"}`} className={cn("flex h-full rounded-lg hover:bg-accent",
            stages ? "flex-col items-center justify-center gap-2 bg-accent/60 px-0.5 py-5 text-center"
              : "items-start gap-2 border bg-card px-3 py-4 @max-sm:py-3 @max-sm:px-2")}>
            <span className={cn("shrink-0 text-primary", !stages && "rounded-md bg-accent p-2 @max-sm:hidden")}><Icon className="size-5" /></span>
            <span className={cn("flex min-w-0 flex-1 flex-col justify-between gap-1 self-stretch wrap-anywhere", stages && "items-center")}>
              <span className={cn("text-sm", stages ? "font-medium" : "text-muted-foreground")}>{name}</span>
              <span className={cn("font-semibold tabular-nums", stages ? "text-lg" : "text-2xl @max-sm:text-xl")}>
                {value?.toLocaleString() ?? "—"}
              </span>
            </span>
          </Link>
          {stages && index < items.length - 1 && (
            <ArrowRight aria-hidden className="absolute top-1/2 -right-4 hidden size-4 -translate-y-1/2 text-muted-foreground @[35rem]:block" />
          )}
        </li>
      ))}
    </ol>
  );
}

function Activity({ o, metrics, claims }: { o: Overview; metrics?: ProjectMetrics; claims?: number }) {
  const [view, setView] = useViewState<string>("chart", "activity");
  const states = countsOf(o.investigations.map(investigationStage));
  const rows = view === "investigations" ? states
    : view === "criteria" ? o.criteria
    : view === "gaps" ? o.gap_status
    : view === "calls" ? metrics?.dispatches
    : metrics && {
      Searches: metrics.completed_searches,
      "Fetch attempts": metrics.dispatches.fetch ?? 0,
      Claims: claims ?? 0,
      "Verified findings": metrics.verification.verified ?? 0,
      "Rejected findings": metrics.verification.rejected ?? 0,
      "Available reports": o.report_count,
    };
  return (
    <Section title="Project activity" actions={
      <Select className="max-w-full" aria-label="Activity chart" value={view} onChange={(e) => setView(e.target.value)}>
        <option value="activity">Research stages</option>
        <option value="investigations">Investigation lifecycle</option>
        <option value="criteria">Criteria</option>
        <option value="gaps">Gap status</option>
        <option value="calls">Agent dispatches</option>
      </Select>
    }>
      {rows && <Bars rows={countRows(rows)} id={view} />}
    </Section>
  );
}

export function CoverageChart({ o, assessments }: { o: Overview; assessments: ReturnType<typeof overviewAssessments> }) {
  const [all, setAll] = useViewState<boolean>("all-coverage", false);
  const colors = ["bg-primary", "bg-blue-400", "bg-slate-200 dark:bg-slate-600"];
  return (
    <Section title="Coverage by investigation" description="Answered criteria out of all criteria in each investigation.">
      <div className="mb-4 flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
        {["Answered", "Partial", "Remaining"].map((name, i) => (
          <span key={name} className="inline-flex items-center gap-1.5"><span className={cn("size-3 rounded-sm", colors[i])} />{name}</span>
        ))}
      </div>
      <ul className="space-y-4">
        {(all ? o.investigations : o.investigations.slice(0, 5)).map((i) => {
          const criteria = Array.from(assessments.get(i.id)?.values() ?? []);
          const complete = criteria.filter((c) => answered(c.status)).length;
          const partial = criteria.filter((c) => c.status === "partial").length;
          const remaining = i.criteria - complete - partial;
          const detail = `${complete} answered, ${partial} partial, ${remaining} remaining`;
          return (
            <li key={i.id} className="space-y-1.5 text-sm">
              <div className="flex items-baseline justify-between gap-3">
                <Link className="truncate text-primary hover:underline" aria-label={`Coverage for ${invName(i)}`} title={i.question} to={`/projects/${o.project.id}/investigations/${i.id}`}>{invName(i)}</Link>
                <span className="shrink-0 tabular-nums">{i.criteria ? `${complete} / ${i.criteria}` : "No criteria"}</span>
              </div>
              {i.criteria > 0 && (
                <div className="flex h-3.5 overflow-hidden rounded-sm" role="img" aria-label={detail} title={detail}>
                  {[complete, partial, remaining].map((n, k) => (
                    <span key={k} className={colors[k]} style={{ width: `${n / i.criteria * 100}%` }} />
                  ))}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {o.investigations.length > 5 && <Toggle open={all} onChange={setAll} className="mt-4">{all ? "Show fewer" : "Show all investigations"}</Toggle>}
    </Section>
  );
}

function Timeline({ o }: { o: Overview }) {
  const runs = o.recent_runs.slice(0, 5).reverse();
  return (
    <Section title="Recent runs" actions={<Link className="text-sm text-primary hover:underline" to={`/projects/${o.project.id}/runs`}>Run history →</Link>}>
      {runs.length ? (
        <div className="@container">
          <ol className="flex flex-col @[31rem]:flex-row" aria-label="Latest runs in chronological order">
            {runs.map((r) => (
              <li key={r.id} className="group flex min-w-0 flex-1 @[31rem]:flex-col">
                <div className="relative mx-2 w-0.5 shrink-0 bg-primary/35 group-first:mt-5 group-last:mb-auto
                  @[31rem]:mx-0 @[31rem]:my-3 @[31rem]:h-0.5 @[31rem]:w-auto @[31rem]:group-first:mt-3 @[31rem]:group-first:ml-[50%] @[31rem]:group-last:mr-[50%] @[31rem]:group-last:mb-3">
                  <span className="absolute top-5 block size-3 -translate-x-[5px] -translate-y-[5px] rounded-full bg-primary ring-4 ring-card group-first:top-0
                    @[31rem]:top-0 @[31rem]:left-1/2 @[31rem]:group-first:left-0 @[31rem]:group-last:left-full" />
                </div>
                <Link to={`/runs/${r.id}`} title={when(r.started_at)}
                  className="mx-1 flex min-w-0 flex-1 flex-wrap items-baseline gap-x-3 gap-y-1 rounded-md p-2 text-sm hover:bg-accent
                    @[31rem]:mt-2 @[31rem]:px-1.5 @[31rem]:flex-col @[31rem]:items-stretch @[31rem]:gap-y-2 @[31rem]:bg-muted/60 @[31rem]:hover:bg-accent">
                  <span className="font-medium capitalize text-primary wrap-anywhere">{label(r.state)}</span>
                  <span className="line-clamp-3 wrap-anywhere">{preview(r.investigation_title || r.question || r.investigation || label(r.kind))}</span>
                  <span className="mt-auto text-muted-foreground">{r.started_at ? new Date(r.started_at).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "Undated"}</span>
                </Link>
              </li>
            ))}
          </ol>
        </div>
      ) : <p className="text-sm text-muted-foreground">No runs recorded.</p>}
    </Section>
  );
}

export function ProjectVisuals({ o, assessments }: { o: Overview; assessments: ReturnType<typeof overviewAssessments> }) {
  const base = `/projects/${o.project.id}`;
  const metrics = useProjectMetrics(o.project.id, !!(o.active_runs.length || o.active_jobs.length));
  const m = metrics.data;
  const totals = m && growth(m.activity).at(-1);
  const [charts, setCharts] = useViewState<boolean>("overview-charts", true);
  const [breakdown, setBreakdown] = useViewState<boolean>("breakdown", false);
  const [moreGaps, setMoreGaps] = useViewState<boolean>("more-gaps", false);
  const assessed = Object.entries(o.criteria).reduce((sum, [status, count]) => sum + (status === "not_assessed" ? 0 : count), 0);
  const gaps = o.open_gaps ?? [];
  const verified = m && (m.verification.verified ?? 0);
  return (
    <div className="@container space-y-4">
      <Measures base={base} items={[
        ["Investigations", o.investigations.length, CalendarDays, "/investigations"],
        ["Open plan gaps", o.open_gap_count, Target, "/knowledge/gaps?status=open"],
        ["Searches", m?.completed_searches, Search, "/resources"],
        ["Source documents", m && (totals?.documents ?? 0), FileStack, "/knowledge/sources"],
        ["Verified findings", verified, ShieldCheck, "/knowledge?verification=verified"],
        ["Recorded spend", usd(o.recorded_usd), Layers, "/resources"],
      ]} />
      {metrics.error && <p className="text-sm text-muted-foreground">Some project metrics are unavailable. <button className="text-primary underline" onClick={() => metrics.refetch()}>Retry</button></p>}
      {o.investigations.length || o.recent_runs.length || m?.activity.length ? (
        <>
          <Toggle open={charts} onChange={setCharts}>{charts ? "Hide charts" : "Show charts"}</Toggle>
          {charts && <div className="grid gap-5 @[64rem]:grid-cols-[1.35fr_1fr]">
            <Section title="Research pipeline" description="Recorded totals at each stage. Each stage counts a different unit.">
              <div className="@container py-2">
                <Measures base={base} stages items={[
                  ["Scope", o.investigations.length, ClipboardList, o.plan ? "/plans" : "/investigations"],
                  ["Search", m?.completed_searches, Search, "/resources"],
                  ["Fetch", m && (m.dispatches.fetch ?? 0), Layers, "/resources"],
                  ["Claims", m && (totals?.claims ?? 0), FileStack, "/knowledge"],
                  ["Verify", verified, CheckCheck, "/knowledge?verification=verified"],
                  ["Assess", assessed, ChartColumn, "/consolidation"],
                  ["Reports", o.report_count, FileText, "/documents"],
                ]} />
              </div>
              <Toggle open={breakdown} onChange={setBreakdown}>Breakdown</Toggle>
              {breakdown && (
                <div className="mt-3 space-y-4 text-sm text-muted-foreground">
                  <p>Scope counts investigations. Searches count completed queries and fetches count attempts. Verification counts evidence records, assessment counts criteria and reports count available research reports.</p>
                  <div>Investigation coverage</div>
                  <Distribution name="Investigations" counts={countsOf(o.investigations.map((i) => i.coverage))} />
                  <div>Criteria</div>
                  <Distribution name="Criteria" counts={o.criteria} />
                  <p>Spend covers provider usage across all runs.</p>
                </div>
              )}
            </Section>
            <Activity o={o} metrics={m} claims={totals?.claims} />
          </div>}
          {charts && <div className="grid gap-5 @[54rem]:grid-cols-2">
            {!!o.investigations.length && <CoverageChart o={o} assessments={assessments} />}
            <Timeline o={o} />
          </div>}
        </>
      ) : null}
      {!!gaps.length && (
        <Section title="Outstanding research" actions={<Link className="text-sm text-primary hover:underline" to={base + "/knowledge/gaps?status=open"}>All open gaps →</Link>}>
          <ul className="divide-y">
            {(moreGaps ? gaps : gaps.slice(0, 3)).map((g) => (
              <GapRow key={g.investigation_id + g.id} gap={g} scope={g.investigation_id}
                investigation={{ to: base + "/investigations/" + g.investigation_id, name: o.investigations.find((i) => i.id === g.investigation_id)?.title || g.investigation }} />
            ))}
          </ul>
          {gaps.length > 3 && <Toggle open={moreGaps} onChange={setMoreGaps}>{moreGaps ? "Show fewer" : `Show ${gaps.length} gaps`}</Toggle>}
        </Section>
      )}
    </div>
  );
}
