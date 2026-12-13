import * as React from "react";
import { Link, NavLink, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { api, type EvidenceDetail } from "@/api/client";
import { useCommand, useConflicts, useConsolidation, useEvidence, useFindings, useGaps, useSources } from "@/api/hooks";
import {
  CoverageBadge,
  Empty,
  errorText,
  ExternalLink,
  KV,
  LifecycleBadge,
  PageHeader,
  Query,
  Section,
  Stat,
  Unavailable,
  useNotify,
  VerificationBadge,
} from "@/components/common";
import { Alert, Badge, Button, Field, Input, Select, Table, TBody, TD, TH, THead, TR, Textarea } from "@/components/ui";
import { cn, label, short, when } from "@/lib/utils";
import { CriteriaTable } from "./project";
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
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap gap-1">
        {tabs.map(([p, t]) => (
          <NavLink
            key={p}
            to={p ? `${base}/${p}` : base}
            end
            className={({ isActive }) =>
              cn("rounded-md px-3 py-1 text-xs text-muted-foreground hover:bg-accent", isActive && "bg-accent font-medium text-foreground")
            }
          >
            {t}
          </NavLink>
        ))}
      </div>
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
    <div className="flex items-center justify-between pt-3 text-xs text-muted-foreground">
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
  const [text, setText] = React.useState("");
  const [verification, setVerification] = React.useState("verified");
  const [offset, setOffset] = React.useState(0);
  const q = useDebounced(text);
  React.useEffect(() => setOffset(0), [q, verification]);
  const findings = useFindings(pid, { q, verification, offset, limit: 50 });
  return (
    <Section
      title="Findings"
      description="Claims with their evidence. A verified finding has a recorded verifier verdict against its passage; it is still model-assessed evidence, not a conclusion."
      actions={
        <div className="flex gap-2">
          <div className="relative">
            <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
            <Input placeholder="Search findings" value={text} onChange={(e) => setText(e.target.value)} className="h-8 w-56 pl-7 text-xs" />
          </div>
          <Select value={verification} onChange={(e) => setVerification(e.target.value)} className="h-8 text-xs" aria-label="Verification">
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
            <div className="mb-3 flex gap-2 text-xs text-muted-foreground">
              {Object.entries(f.counts).map(([k, n]) => (
                <span key={k}>
                  {label(k)} {n}
                </span>
              ))}
            </div>
            {f.items.length ? (
              <Table>
                <THead>
                  <TR>
                    <TH>Finding</TH>
                    <TH>Verdict</TH>
                    <TH>Source</TH>
                    <TH>Period</TH>
                  </TR>
                </THead>
                <TBody>
                  {f.items.map((x) => (
                    <TR key={x.evidence_id}>
                      <TD className="max-w-2xl">
                        <Link to={`/evidence/${x.evidence_id}`} className="hover:underline">
                          {x.text}
                        </Link>
                        <div className="text-[11px] text-muted-foreground">
                          {x.kind} · {x.stance}
                        </div>
                      </TD>
                      <TD>
                        <VerificationBadge value={x.verification} />
                      </TD>
                      <TD className="max-w-[18rem] text-xs">
                        <ExternalLink href={x.source.url}>{x.source.publisher || x.source.title}</ExternalLink>
                      </TD>
                      <TD className="text-xs">{x.time_period ?? "—"}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            ) : (
              <Empty title="No findings match" />
            )}
            <Pager total={f.total} offset={offset} limit={50} onChange={setOffset} />
          </>
        )}
      </Query>
    </Section>
  );
}

function SourcesView({ pid }: { pid: string }) {
  const [text, setText] = React.useState("");
  const [offset, setOffset] = React.useState(0);
  const q = useDebounced(text);
  React.useEffect(() => setOffset(0), [q]);
  const sources = useSources(pid, { q, offset, limit: 50 });
  return (
    <Section
      title="Sources"
      description="Retrieved sources with their recorded retrieval state. Acquisition always respected configured permissions and robots.txt."
      actions={
        <div className="relative">
          <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
          <Input placeholder="Search sources" value={text} onChange={(e) => setText(e.target.value)} className="h-8 w-56 pl-7 text-xs" />
        </div>
      }
    >
      <Query q={sources}>
        {(s) => (
          <>
            <Table>
              <THead>
                <TR>
                  <TH>Source</TH>
                  <TH>Retrieval</TH>
                  <TH>Verified evidence</TH>
                  <TH>Versions</TH>
                  <TH>Retrieved</TH>
                </TR>
              </THead>
              <TBody>
                {s.items.map((x) => (
                  <TR key={x.id}>
                    <TD className="max-w-2xl">
                      <div className="text-sm">{x.title}</div>
                      <ExternalLink href={x.url}>
                        <span className="text-[11px]">{x.url}</span>
                      </ExternalLink>
                      {x.license_constraints ? <div className="text-[11px] text-amber-700">{x.license_constraints}</div> : null}
                    </TD>
                    <TD>
                      <Badge tone={x.retrieval_status === "retrieved" ? "green" : "amber"}>{label(x.retrieval_status)}</Badge>
                    </TD>
                    <TD className="tabular-nums">{x.verified_evidence}</TD>
                    <TD className="tabular-nums">{x.versions}</TD>
                    <TD className="whitespace-nowrap text-xs text-muted-foreground">{when(x.retrieved_at)}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
            {!s.items.length ? <Empty title="No sources match" /> : null}
            <Pager total={s.total} offset={offset} limit={50} onChange={setOffset} />
          </>
        )}
      </Query>
    </Section>
  );
}

function GapsList({ pid }: { pid: string }) {
  const gaps = useGaps(pid);
  const [status, setStatus] = React.useState("open");
  return (
    <Section
      title="Knowledge gaps"
      description="From each investigation's latest research plan. Gaps are what the evidence does not yet document."
      actions={
        <Select value={status} onChange={(e) => setStatus(e.target.value)} className="h-8 text-xs" aria-label="Gap status">
          <option value="open">Open</option>
          <option value="">All</option>
          <option value="exhausted">Exhausted</option>
          <option value="closed">Closed</option>
        </Select>
      }
    >
      <Query q={gaps}>
        {(rows) => {
          const shown = rows.filter((g) => !status || g.status === status);
          if (!shown.length) return <Empty title="No gaps" />;
          return (
            <Table>
              <THead>
                <TR>
                  <TH>Gap</TH>
                  <TH>Investigation</TH>
                  <TH>Status</TH>
                  <TH>Attempts</TH>
                  <TH>Evidence</TH>
                </TR>
              </THead>
              <TBody>
                {shown.map((g) => (
                  <TR key={`${g.investigation_id}-${g.id}`}>
                    <TD className="max-w-xl">
                      <div className="text-sm">{g.text}</div>
                      <div className="font-mono text-[10px] text-muted-foreground">
                        {g.id} · criterion {g.criterion_id ?? "—"}
                      </div>
                    </TD>
                    <TD className="max-w-xs text-xs">
                      <Link to={`/projects/${pid}/investigations/${g.investigation_id}`} className="line-clamp-2 hover:underline">
                        {g.investigation}
                      </Link>
                    </TD>
                    <TD>
                      <Badge tone={g.status === "open" ? "amber" : g.status === "exhausted" ? "red" : "neutral"}>{label(g.status)}</Badge>
                    </TD>
                    <TD className="tabular-nums">{g.attempts ?? "—"}</TD>
                    <TD className="tabular-nums">{g.evidence ?? "—"}</TD>
                  </TR>
                ))}
              </TBody>
            </Table>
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
          <Section title="Contradictions" description="Recorded contradictions between claims.">
            {c.contradictions.length ? (
              <ul className="flex flex-col gap-2 text-sm">
                {c.contradictions.map((x, i) => (
                  <li key={i} className="rounded-md border p-2">
                    {String(x.description ?? x.text ?? JSON.stringify(x))}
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
                  <li key={i} className="rounded-md border p-2">
                    {String(x.text ?? JSON.stringify(x))}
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

/* ------------------------------------------------------------------ evidence */

export function EvidencePage() {
  const { eid = "" } = useParams();
  const navigate = useNavigate();
  const q = useEvidence(eid);
  return (
    <Query q={q} rows={6}>
      {(e) => <EvidenceView e={e} back={() => navigate(-1)} />}
    </Query>
  );
}

function EvidenceView({ e, back }: { e: EvidenceDetail; back: () => void }) {
  const verdict = (e.verdict ?? {}) as Record<string, unknown>;
  const passage = (e.passage ?? {}) as Record<string, unknown>;
  const document = (e.document ?? {}) as Record<string, unknown>;
  const source = e.source_detail as Record<string, unknown>;
  return (
    <>
      <PageHeader
        title={e.text}
        crumbs={[{ label: "Back" }, { label: `Evidence ${short(e.evidence_id)}` }]}
        description={
          <div className="mt-1 flex flex-wrap gap-1.5">
            <VerificationBadge value={e.verification} />
            <Badge tone="outline">{e.kind}</Badge>
            <Badge tone="outline">{e.stance}</Badge>
          </div>
        }
        actions={
          <Button variant="outline" size="sm" onClick={back}>
            <ChevronLeft /> Back
          </Button>
        }
      />
      <div className="grid gap-5 xl:grid-cols-[3fr_2fr]">
        <div className="flex flex-col gap-5">
          <Section title="Source passage" description={`${e.locator} · extracted by ${label(e.extraction_method)}`}>
            {passage.text ? (
              <blockquote className="whitespace-pre-wrap border-l-4 pl-3 text-sm text-muted-foreground">{String(passage.text)}</blockquote>
            ) : (
              <Unavailable text="passage not stored" />
            )}
            {e.excerpt && e.excerpt !== passage.text ? (
              <div className="mt-3 text-xs">
                <span className="text-muted-foreground">Excerpt: </span>
                {e.excerpt}
              </div>
            ) : null}
          </Section>
          <Section title="Verifier verdict" description="The verifier's recorded assessment of this passage against the claim.">
            {e.verdict ? (
              <KV
                items={[
                  ["Supported", String(verdict.supported ?? "—")],
                  ["Support basis", label(String(verdict.support_basis ?? verdict.support ?? "—"))],
                  ["Rationale", String(verdict.rationale ?? "—")],
                  ["Original source", String(verdict.original_source ?? "—")],
                  ["Time matches", String(verdict.time_matches ?? "—")],
                  ["Scope matches", String(verdict.scope_matches ?? "—")],
                  ["Jurisdiction matches", String(verdict.jurisdiction_matches ?? "—")],
                ]}
              />
            ) : (
              <Unavailable text="no verdict recorded" />
            )}
          </Section>
          {e.other_evidence.length ? (
            <Section title="Other evidence for this claim">
              <ul className="flex flex-col gap-1 text-sm">
                {e.other_evidence.map((o, i) => (
                  <li key={i}>
                    <Link to={`/evidence/${String(o.id)}`} className="text-primary hover:underline">
                      {short(String(o.id))}
                    </Link>{" "}
                    <VerificationBadge value={String(o.verification_status ?? o.verification ?? "")} />
                  </li>
                ))}
              </ul>
            </Section>
          ) : null}
        </div>
        <div className="flex flex-col gap-5">
          <Section title="Source">
            <KV
              items={[
                ["Title", e.source.title],
                ["Publisher", e.source.publisher ?? <Unavailable />],
                ["Original URL", <ExternalLink href={String(source.original_url ?? e.source.url)} />],
                ["Published", source.published_at ? when(String(source.published_at)) : <Unavailable />],
                ["Retrieved", when(String(source.retrieved_at ?? ""))],
                ["Retrieval", label(String(source.retrieval_status ?? ""))],
                ["Licence constraints", source.license_constraints ? String(source.license_constraints) : <Unavailable text="none recorded" />],
              ]}
            />
          </Section>
          <Section title="Provenance">
            <KV
              items={[
                ["Claim", short(e.claim_id)],
                ["Jurisdiction", e.jurisdiction ?? "—"],
                ["Period", e.time_period ?? "—"],
                ["Units", e.units ?? "—"],
                ["Found in run", e.found_in_run ? <Link to={`/runs/${e.found_in_run}`} className="text-primary hover:underline">{short(e.found_in_run)}</Link> : "—"],
                ["Document", document.id ? `${short(String(document.id))} · ${Number(document.byte_size ?? 0).toLocaleString()} bytes` : "—"],
                ["Document retrieved", document.retrieved_at ? when(String(document.retrieved_at)) : "—"],
              ]}
            />
          </Section>
        </div>
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ consolidation */

export function ConsolidationTab({ pid }: { pid: string }) {
  const q = useConsolidation(pid);
  return (
    <Query q={q}>
      {(c) => (
        <div className="flex flex-col gap-5">
          <Alert tone="info" title="Inventory, not a synthesis">
            {c.synthesis_note}
          </Alert>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Stat label="Investigations" value={c.investigations.length} />
            <Stat label="Criteria" value={c.investigations.reduce((a, i) => a + i.criteria.length, 0)} />
            <Stat label="Evidence cited" value={c.unique_evidence_cited} hint="Distinct, across criteria" />
            <Stat label="Verified claims cited" value={c.unique_verified_claims_cited} />
          </div>
          {c.investigations.map((i) => (
            <Section
              key={i.id}
              title={<span className="line-clamp-2">{i.question}</span>}
              actions={
                <div className="flex gap-1">
                  <LifecycleBadge value={i.lifecycle} />
                  <CoverageBadge value={i.coverage} />
                </div>
              }
            >
              <CriteriaTable criteria={i.criteria} />
            </Section>
          ))}
          <AssessmentNotes pid={pid} notes={c.assessments} />
        </div>
      )}
    </Query>
  );
}

function AssessmentNotes({ pid, notes }: { pid: string; notes: Record<string, unknown>[] }) {
  const notify = useNotify();
  const [text, setText] = React.useState("");
  const [rationale, setRationale] = React.useState("");
  const [assumptions, setAssumptions] = React.useState("");
  const save = useCommand((body: object) => api.post(`/projects/${pid}/assessments`, body));
  return (
    <Section title="Your assessment notes" description="Your own interpretation, rationale and assumptions, recorded and attributed to you. The engine does not generate these.">
      <div className="flex flex-col gap-4">
        {notes.length ? (
          <ul className="flex flex-col gap-3">
            {notes.map((n, i) => {
              const d = (n.details ?? n) as Record<string, unknown>;
              return (
                <li key={i} className="rounded-md border p-3 text-sm">
                  <div className="whitespace-pre-wrap">{String(d.text ?? "")}</div>
                  {d.rationale ? <div className="mt-1 text-xs text-muted-foreground">Rationale: {String(d.rationale)}</div> : null}
                  {(d.assumptions as string[] | undefined)?.length ? (
                    <div className="mt-1 text-xs text-muted-foreground">Assumptions: {(d.assumptions as string[]).join("; ")}</div>
                  ) : null}
                  <div className="mt-1 text-[11px] text-muted-foreground">{when(String(n.at ?? ""))}</div>
                </li>
              );
            })}
          </ul>
        ) : null}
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
                  },
                },
              )
            }
          >
            Record assessment
          </Button>
        </div>
      </div>
    </Section>
  );
}
