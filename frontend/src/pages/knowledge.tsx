import * as React from "react";
import { NavLink, Route, Routes, useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { api, type Sources } from "@/api/client";
import { useCommand, useConflicts, useConsolidation, useFindings, useGaps, useOverview, useSources } from "@/api/hooks";
import { Empty, errorText, ExternalLink, KV, Query, Section, useNotify } from "@/components/common";
import { countsOf, Distribution } from "@/components/charts";
import { EvidenceGrowth } from "@/components/growth";
import { InvestigationDigest } from "@/components/assessments";
import { ExpandText, Metric, Toggle, useViewState } from "@/components/reading";
import { FindingRow, GapRow } from "@/components/records";
import { Alert, Button, Card, Field, Input, Select, Textarea } from "@/components/ui";
import { cn, label, preview, when } from "@/lib/utils";
import { lines } from "./projects";

export function KnowledgeTab({ pid }: { pid: string }) {
  const base = `/projects/${pid}/knowledge`;
  const tabs = [
    ["", "Findings"],
    ["sources", "Sources"],
    ["gaps", "Knowledge gaps"],
    ["conflicts", "Contradictions and assumptions"],
  ];
  return (
    <div className="flex flex-col gap-6">
      <nav aria-label="Knowledge sections" className="flex flex-wrap gap-1">
        {tabs.map(([p, t]) => (
          <NavLink
            key={p}
            to={p ? `${base}/${p}` : base}
            end
            className={({ isActive }) =>
              cn("rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent", isActive && "bg-accent font-medium text-foreground")
            }
          >
            {t}
          </NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<FindingsView pid={pid} />} />
        <Route path="sources" element={<SourcesView pid={pid} />} />
        <Route path="gaps" element={<GapsList pid={pid} />} />
        <Route path="conflicts" element={<ConflictsView pid={pid} />} />
      </Routes>
    </div>
  );
}

function Pager({ total, offset, limit, onChange }: { total: number; offset: number; limit: number; onChange: (o: number) => void }) {
  return (
    <div className="flex items-center justify-between pt-3 text-sm text-muted-foreground">
      <span>
        {total ? offset + 1 : 0}–{Math.min(offset + limit, total)} of {total}
      </span>
      <div className="flex gap-1">
        <Button size="sm" variant="outline" disabled={offset === 0} onClick={() => onChange(Math.max(0, offset - limit))} aria-label="Previous page">
          <ChevronLeft />
        </Button>
        <Button size="sm" variant="outline" disabled={offset + limit >= total} onClick={() => onChange(offset + limit)} aria-label="Next page">
          <ChevronRight />
        </Button>
      </div>
    </div>
  );
}

function useDebounced<T>(value: T, ms = 300): T {
  const [v, setV] = React.useState(value);
  React.useEffect(() => {
    const t = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(t);
  }, [value, ms]);
  return v;
}

function FindingsView({ pid }: { pid: string }) {
  const [text, setText] = useViewState<string>("text", "");
  const [params, setParams] = useSearchParams();
  const [savedVerification, setVerification] = useViewState<string>("verification", "verified");
  const [savedOffset, setOffset] = useViewState<number>("offset", 0);
  const linked = params.get("verification") === "verified";
  const verification = linked ? "verified" : savedVerification;
  const offset = linked ? 0 : savedOffset;
  const [showGrowth, setGrowth] = useViewState<boolean>("growth", false);
  const q = useDebounced(linked ? "" : text);
  function changeFilter(search: string, verdict: string, page: number) {
    if (linked) setParams({}, { replace: true });
    setText(search);
    setVerification(verdict);
    setOffset(page);
  }
  const findings = useFindings(pid, { q, verification, offset, limit: 50 });
  return (
    <div className="space-y-5">
      <Toggle open={showGrowth} onChange={setGrowth}>{showGrowth ? "Hide evidence growth" : "Evidence growth"}</Toggle>
      {showGrowth && <EvidenceGrowth pid={pid} />}
      <Section
        title="Findings"
        description="Verification reflects a model’s assessment of the source passage."
        actions={
          <div className="flex flex-wrap gap-2">
            <div className="relative">
              <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
              <Input aria-label="Search findings" placeholder="Search findings" value={linked ? "" : text} onChange={(e) => changeFilter(e.target.value, verification, 0)} className="w-full pl-8 sm:w-56" />
            </div>
            <Select value={verification} onChange={(e) => changeFilter(linked ? "" : text, e.target.value, 0)} aria-label="Verification">
              <option value="verified">Verified</option>
              <option value="rejected">Rejected</option>
              <option value="">All</option>
            </Select>
          </div>
        }
      >
        <Query q={findings}>
          {(f) => (
            <>
              <div className="mb-5">
                <Distribution name="Project findings" counts={f.counts} />
              </div>
              {f.items.length ? (
                <ul className="divide-y">
                  {f.items.map((x) => (
                    <FindingRow key={x.evidence_id} finding={x} showVerdict={!verification || x.verification !== verification} />
                  ))}
                </ul>
              ) : (
                <Empty title="No findings match" />
              )}
              <Pager total={f.total} offset={offset} limit={50} onChange={(n) => changeFilter(linked ? "" : text, verification, n)} />
            </>
          )}
        </Query>
      </Section>
    </div>
  );
}

function SourcesView({ pid }: { pid: string }) {
  const [text, setText] = useViewState<string>("text", "");
  const [offset, setOffset] = useViewState<number>("offset", 0);
  const q = useDebounced(text);
  const sources = useSources(pid, { q, offset, limit: 50 });
  return (
    <Section
      title="Sources"
      actions={
        <div className="relative">
          <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
          <Input aria-label="Search sources" placeholder="Search sources" value={text} onChange={(e) => { setText(e.target.value); setOffset(0); }} className="w-full pl-8 sm:w-56" />
        </div>
      }
    >
      <Query q={sources}>
        {(s) => (
          <>
            {s.items.length ? (
              <ul className="divide-y">
                {s.items.map((source) => <SourceRow key={source.id} source={source} />)}
              </ul>
            ) : <Empty title="No sources match" />}
            <Pager total={s.total} offset={offset} limit={50} onChange={setOffset} />
          </>
        )}
      </Query>
    </Section>
  );
}

function SourceRow({ source: s }: { source: Sources["items"][number] }) {
  const [open, setOpen] = useViewState<boolean>(`source:${s.id}`, false);
  return (
    <li className="space-y-2 py-4 first:pt-1 wrap-anywhere">
      <div className="flex flex-wrap items-start justify-between gap-x-4">
        <Toggle open={open} onChange={setOpen} className="max-w-[82ch] items-start gap-2 text-base font-normal text-foreground [&_svg]:mt-1">
          {open ? s.title : preview(s.title, 120)}
        </Toggle>
        <span className={cn("py-1 text-sm", s.retrieval_status === "retrieved" ? "text-muted-foreground" : "text-amber-700 dark:text-amber-400")}>
          {label(s.retrieval_status)}
        </span>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 pl-6 text-sm text-muted-foreground">
        <ExternalLink href={s.url}>{open ? s.url : preview(s.publisher || s.url, 65)}</ExternalLink>
        <span>Verified evidence ({s.verified_evidence})</span>
      </div>
      {s.license_constraints && <p className="pl-6 text-sm text-amber-700 dark:text-amber-400">{s.license_constraints}</p>}
      {open && <KV className="pl-6 pt-2" items={[
        ["Publisher", s.publisher],
        ["Published", when(s.published_at)],
        ["Retrieved", when(s.retrieved_at)],
        ["Versions", s.versions],
      ]} />}
    </li>
  );
}

function GapsList({ pid }: { pid: string }) {
  const gaps = useGaps(pid);
  const overview = useOverview(pid);
  const titles = new Map(overview.data?.investigations.map((i) => [i.id, i.title]));
  const [params, setParams] = useSearchParams();
  const [savedStatus, setStatus] = useViewState<string>("gap-filter", "outstanding");
  const status = params.get("status") === "open" ? "outstanding" : savedStatus;
  const statuses = new Set(["open", ...(gaps.data ?? []).map((g) => g.status), "exhausted", "closed"]);
  return (
    <Section
      title="Knowledge gaps"
      description="Latest research plans, including their retained history of closed gaps."
      actions={
        <Select value={status} aria-label="Gap status" onChange={(e) => {
          setStatus(e.target.value);
          if (params.has("status")) setParams({}, { replace: true });
        }}>
          <option value="outstanding">All outstanding</option>
          <option value="">All statuses</option>
          {[...statuses].map((value) => <option key={value} value={value}>{label(value)}</option>)}
        </Select>
      }
    >
      <Query q={gaps}>
        {(rows) => {
          const shown = rows.filter((g) => status === "outstanding" ? g.status !== "closed" : !status || g.status === status);
          return (
            <div className="space-y-5">
              {!!rows.length && <Distribution name="Plan gaps" counts={countsOf(rows.map((g) => g.status))} />}
              {!shown.length && <Empty title="No gaps" />}
            <ul className="divide-y">
              {shown.map((g) => (
                <GapRow key={`${g.investigation_id}-${g.id}`} gap={g} scope={g.investigation_id} showStatus={!status || status === "outstanding"}
                  investigation={{ to: `/projects/${pid}/investigations/${g.investigation_id}`, name: titles.get(g.investigation_id) || g.investigation }} />
              ))}
            </ul>
            </div>
          );
        }}
      </Query>
    </Section>
  );
}

function ConflictsView({ pid }: { pid: string }) {
  const q = useConflicts(pid);
  return (
    <Query q={q}>
      {(c) => (
        <div className="grid gap-5 xl:grid-cols-2">
          <Section title="Contradictions">
            {c.contradictions.length ? (
              <ul className="flex flex-col gap-2 text-sm">
                {c.contradictions.map((x, i) => (
                  <li key={i} className="py-2 text-base">
                    <ExpandText id={`contradiction:${x.id ?? i}`} text={String(x.description ?? x.text ?? JSON.stringify(x))} />
                  </li>
                ))}
              </ul>
            ) : (
              <Empty title="No contradictions recorded" />
            )}
          </Section>
          <Section title="Assumptions" description={`${c.rejected_evidence} evidence item(s) were rejected by the verifier.`}>
            {c.assumptions.length ? (
              <ul className="flex flex-col gap-2 text-sm">
                {c.assumptions.map((x, i) => (
                  <li key={i} className="py-2 text-base">
                    <ExpandText id={`assumption:${x.id ?? i}`} text={String(x.text ?? JSON.stringify(x))} />
                  </li>
                ))}
              </ul>
            ) : (
              <Empty title="No assumptions recorded" />
            )}
          </Section>
        </div>
      )}
    </Query>
  );
}

/* ------------------------------------------------------------------ consolidation */

export function ConsolidationTab({ pid }: { pid: string }) {
  const q = useConsolidation(pid);
  const [about, setAbout] = useViewState<boolean>("about", false);
  return (
    <Query q={q}>
      {(c) => (
        <div className="flex flex-col gap-7">
          <Card className="grid grid-cols-2 gap-5 px-4 py-5 sm:grid-cols-4 sm:px-6">
            <Metric title="Investigations" value={c.investigations.length} />
            <Metric title="Criteria" value={c.investigations.reduce((a, i) => a + i.criteria.length, 0)} />
            <Metric title="Distinct evidence cited" value={c.unique_evidence_cited} />
            <Metric title="Verified claims cited" value={c.unique_verified_claims_cited} />
          </Card>
          <Section title="Research inventory" description="Recorded findings by investigation. Each preview shows one criterion answer."
            actions={<Toggle open={about} onChange={setAbout}>About this inventory</Toggle>}>
            {!!c.investigations.length && <div className="mb-5">
              <Distribution name="Criteria" counts={countsOf(c.investigations.flatMap((i) => i.criteria.map((criterion) => criterion.status)))} />
            </div>}
            {about && <p className="mb-5 max-w-[80ch] text-sm text-muted-foreground">{c.synthesis_note}</p>}
            <div className="divide-y">
              {c.investigations.map((i) => (
                <InvestigationDigest key={i.id} pid={pid} investigation={i} criteria={i.criteria} />
              ))}
            </div>
            {!c.investigations.length && <Empty title="No investigations yet" />}
          </Section>
          <AssessmentNotes pid={pid} notes={c.assessments} />
        </div>
      )}
    </Query>
  );
}

function AssessmentNotes({ pid, notes }: { pid: string; notes: Record<string, unknown>[] }) {
  const notify = useNotify();
  const [editing, setEditing] = useViewState<boolean>("assessment-form", false);
  const [text, setText] = React.useState("");
  const [rationale, setRationale] = React.useState("");
  const [assumptions, setAssumptions] = React.useState("");
  const save = useCommand((body: object) => api.post(`/projects/${pid}/assessments`, body));
  return (
    <Section title="Your assessment notes" description="Notes are recorded and attributed to you." actions={<Toggle open={editing} onChange={setEditing}>{editing ? "Hide form" : "Add assessment"}</Toggle>}>
      <div className="flex flex-col gap-4">
        {notes.length ? (
          <ul className="flex flex-col gap-3">
            {notes.map((n, i) => {
              const d = (n.details ?? n) as Record<string, unknown>;
              return (
                <li key={i} className="space-y-1 py-3 text-base wrap-anywhere">
                  <ExpandText id={`note:${n.at ?? i}`} text={String(d.text ?? "")} />
                  {d.rationale ? (
                    <div className="text-sm text-muted-foreground">
                      Rationale · <ExpandText id={`rationale:${n.at ?? i}`} text={String(d.rationale)} />
                    </div>
                  ) : null}
                  {(d.assumptions as string[] | undefined)?.length ? (
                    <div className="text-sm text-muted-foreground">
                      Assumptions · <ExpandText id={`assumptions:${n.at ?? i}`} text={(d.assumptions as string[]).join(" · ")} />
                    </div>
                  ) : null}
                  <div className="mt-1 text-sm text-muted-foreground">{when(String(n.at ?? ""))}</div>
                </li>
              );
            })}
          </ul>
        ) : null}
        {editing && (
          <>
            <Field label="Assessment">
              <Textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} />
            </Field>
            <div className="grid gap-4 md:grid-cols-2">
              <Field label="Rationale">
                <Textarea rows={2} value={rationale} onChange={(e) => setRationale(e.target.value)} />
              </Field>
              <Field label="Assumptions" hint="One per line.">
                <Textarea rows={2} value={assumptions} onChange={(e) => setAssumptions(e.target.value)} />
              </Field>
            </div>
            {save.error ? <Alert tone="error">{errorText(save.error)}</Alert> : null}
            <div className="flex justify-end">
              <Button
                disabled={!text.trim() || save.isPending}
                onClick={() =>
                  save.mutate(
                    { text, rationale, assumptions: lines(assumptions).slice(0, 20) },
                    {
                      onSuccess: () => {
                        notify("success", "Assessment recorded");
                        setText("");
                        setRationale("");
                        setAssumptions("");
                        setEditing(false);
                      },
                    },
                  )
                }
              >
                Record assessment
              </Button>
            </div>
          </>
        )}
      </div>
    </Section>
  );
}
