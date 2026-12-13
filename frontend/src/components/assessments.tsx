import { Link } from "react-router-dom";
import type { Criterion, InvestigationSummary, Overview } from "@/api/client";
import { answered, label, preview, usd, when } from "@/lib/utils";
import { CriterionBadge, Empty, InvestigationName, KV } from "./common";
import { EvidenceButton } from "./evidence";
import { Disclosure, ExpandText, Toggle, useViewState } from "./reading";
import { Badge, Dialog, DialogHeader, DialogTrigger, SheetContent } from "./ui";

type Assessment = Pick<Criterion, "id" | "title" | "text" | "status" | "assessed_at" | "answer" | "gaps">
  & Partial<Pick<Criterion, "stale" | "exhausted" | "evidence_ids" | "search_value">>
  & { evidence?: number };

// Partial answers occur in both lists. Merge within an investigation, since
// criterion identifiers can repeat across investigations.
export function overviewAssessments(o: Overview) {
  const byInvestigation = new Map<string, Map<string, Assessment>>();
  for (const c of [...o.established, ...o.unanswered]) {
    let rows = byInvestigation.get(c.investigation_id);
    if (!rows) {
      rows = new Map();
      byInvestigation.set(c.investigation_id, rows);
    }
    const previous = rows.get(c.criterion_id);
    rows.set(c.criterion_id, {
      id: c.criterion_id, title: c.title, text: c.text, status: c.status, assessed_at: c.assessed_at,
      answer: "answer" in c ? c.answer : previous?.answer ?? null,
      evidence: "evidence" in c ? c.evidence : previous?.evidence,
      gaps: "gaps" in c ? c.gaps : [],
    });
  }
  return byInvestigation;
}

function Status({ c }: { c: Assessment }) {
  return (
    <span className="flex flex-wrap items-center gap-2">
      <CriterionBadge value={c.status} />
      {c.stale && <Badge tone="amber">stale</Badge>}
      {c.exhausted && <Badge tone="red">search exhausted</Badge>}
    </span>
  );
}

function Citations({ c }: { c: Assessment }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted-foreground">
      {c.assessed_at && <span>Assessed {when(c.assessed_at)}</span>}
      {c.evidence !== undefined && <span>Evidence ({c.evidence})</span>}
      {c.evidence_ids?.length ? <EvidenceButton ids={c.evidence_ids} /> : null}
    </div>
  );
}

function GapTexts({ gaps }: { gaps: string[] }) {
  return <ul className="list-disc space-y-2 pl-5">{gaps.map((text, n) => <li key={n}>{text}</li>)}</ul>;
}

export function CriteriaTable({ criteria, scope }: { criteria: Assessment[]; scope: string }) {
  if (!criteria.length) return <Empty title="No criteria recorded" />;
  return (
    <div className="max-w-[85ch] space-y-1">
      {criteria.map((c) => (
        <Disclosure key={c.id} id={`${scope}:criterion:${c.id}`} title={
          <span className="flex flex-1 flex-wrap items-center justify-between gap-2">
            <span className="min-w-0 flex-[1_1_18rem] font-medium">{preview(c.title || c.text, 95)}</span>
            <Status c={c} />
          </span>
        }>
          <p className="text-sm text-muted-foreground">{c.id} · {c.text}</p>
          {c.answer && <p className="whitespace-pre-wrap">{c.answer}</p>}
          {c.gaps.length > 0 && <GapTexts gaps={c.gaps} />}
          {c.search_value && <p className="text-sm">Further search value — {label(c.search_value)}</p>}
          <Citations c={c} />
        </Disclosure>
      ))}
    </div>
  );
}

type Investigation = Pick<InvestigationSummary, "id" | "question" | "title" | "coverage" | "role" | "lifecycle">
  & Partial<Pick<InvestigationSummary, "executions" | "spend_usd">>;

export function InvestigationDigest({ pid, investigation: i, criteria, summaries = [] }: {
  pid: string;
  investigation: Investigation;
  criteria: Assessment[];
  summaries?: Overview["documents"];
}) {
  const [findingsOpen, showFindings] = useViewState<boolean>(`${i.id}:findings`, false);
  const [criteriaOpen, showCriteria] = useViewState<boolean>(`${i.id}:criteria`, false);
  const [gapsOpen, showGaps] = useViewState<boolean>(`${i.id}:gaps`, false);
  const findings = criteria.filter((c): c is Assessment & { answer: string } => !!c.answer);
  const first = findings.find((c) => !c.stale && answered(c.status)) ?? findings.find((c) => !c.stale) ?? findings[0];
  const gaps = criteria.filter((c) => c.gaps.length);
  const outstanding = criteria.filter((c) => !answered(c.status)).length;
  const gapCount = gaps.reduce((total, c) => total + c.gaps.length, 0);
  const details: [string, React.ReactNode][] = [
    ["Lifecycle", label(i.lifecycle)],
    ["Coverage", label(i.coverage)],
  ];
  if (i.role) details.push(["Role", i.role]);
  if (i.executions !== undefined) details.push(["Executions", i.executions], ["Spent", usd(i.spend_usd)]);
  return (
    <article className="space-y-3 py-6 wrap-anywhere first:pt-1 last:pb-0">
      <div className="flex flex-wrap items-baseline justify-between gap-x-5 gap-y-1">
        <h3 className="text-lg">
          <Link to={`/projects/${pid}/investigations/${i.id}`} className="hover:underline">
            <InvestigationName title={i.title} question={i.question} />
          </Link>
        </h3>
        <div className="flex flex-wrap items-center gap-4 text-sm">
          <span className="text-muted-foreground">Coverage · {label(i.coverage)}</span>
          <Dialog>
            <DialogTrigger className="text-primary hover:underline">Details</DialogTrigger>
            <SheetContent>
              <DialogHeader title="Investigation details" />
              {i.title && <h3 className="text-lg font-medium">{i.title}</h3>}
              <p className="whitespace-pre-wrap">{i.question}</p>
              <KV items={details} />
            </SheetContent>
          </Dialog>
        </div>
      </div>
      {!findingsOpen && first?.answer && (
        <p className="max-w-[80ch]">
          {!answered(first.status) && <span className="font-medium capitalize">{label(first.status)} · </span>}
          {first.stale && <span className="font-medium text-amber-700 dark:text-amber-400">Stale · </span>}
          {preview(first.answer, 180)}
        </p>
      )}
      {!first && <p className="text-sm text-muted-foreground">No recorded answers yet.</p>}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-sm empty:hidden">
        {findings.length > 0 && <Toggle open={findingsOpen} onChange={showFindings}>Findings ({findings.length})</Toggle>}
        {criteria.length > 0 && <Toggle open={criteriaOpen} onChange={showCriteria}>Criteria ({criteria.length})</Toggle>}
        {gapCount > 0 && <Toggle open={gapsOpen} onChange={showGaps}>Outstanding gaps ({gapCount})</Toggle>}
        {summaries.map((d) => (
          <Link key={d.id} className="font-medium text-primary hover:underline" title={when(d.date)}
            to={`/projects/${pid}/documents?doc=${encodeURIComponent(d.id)}`}>
            {d.type === "programme_summary" ? "Programme summary" : "Executive summary"}
          </Link>
        ))}
      </div>
      {findingsOpen && findings.length > 0 && (
        <div className="max-w-[80ch] space-y-5 py-2">
          <h4 className="font-semibold">Recorded findings</h4>
          {findings.map((c) => (
            <div key={c.id} className="space-y-2">
              <div className="flex flex-wrap items-center gap-2 font-medium">{preview(c.title || c.text)} <Status c={c} /></div>
              <ExpandText id={`${i.id}:answer:${c.id}`} text={c.answer} limit={500} />
              <Citations c={c} />
            </div>
          ))}
        </div>
      )}
      {criteriaOpen && criteria.length > 0 && (
        <div className="py-2">
          <h4 className="mb-2 font-semibold">Criteria</h4>
          <p className="mb-3 text-sm text-muted-foreground">
            {outstanding ? `Without a sufficient answer · ${outstanding} of ${criteria.length}` : "All criteria have sufficient answers."}
          </p>
          <CriteriaTable criteria={criteria} scope={i.id} />
        </div>
      )}
      {gapsOpen && gapCount > 0 && (
        <div className="max-w-[80ch] space-y-4 py-2">
          <h4 className="font-semibold">Outstanding gaps from assessments</h4>
          {gaps.map((c) => (
            <div key={c.id} className="space-y-2">
              <div className="font-medium">{preview(c.title || c.text)}</div>
              <GapTexts gaps={c.gaps} />
            </div>
          ))}
        </div>
      )}
    </article>
  );
}
