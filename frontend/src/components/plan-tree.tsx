import { Link } from "react-router-dom";
import { FolderTree, ListChecks } from "lucide-react";
import type { Consolidation, PlanDetail, PlanSummary } from "@/api/client";
import { useConsolidation, usePlan } from "@/api/hooks";
import { label, preview } from "@/lib/utils";
import { Query, Section } from "./common";
import { EvidenceButton } from "./evidence";
import { Disclosure, Toggle, useViewState } from "./reading";
import { Select } from "./ui";

export function PlanTree({ pid, revisions }: { pid: string; revisions: PlanSummary[] }) {
  const [revision, select] = useViewState<string>("tree-revision", "");
  const current = revisions.find((p) => p.id === revision) ?? revisions.find((p) => p.status === "approved") ?? revisions[0];
  const plan = usePlan(current.id);
  const records = useConsolidation(pid);
  return (
    <Section title="Plan structure" actions={
      <Select value={current.id} onChange={(e) => select(e.target.value)} aria-label="Plan revision">
        {revisions.map((p) => <option key={p.id} value={p.id}>Revision {p.revision} · {label(p.status)}</option>)}
      </Select>
    }>
      <Query q={plan}>
        {(p) => (
          <>
            <Link className="inline-flex items-center gap-2 font-medium text-primary hover:underline" to={`/projects/${pid}/plans/${p.id}`}>
              <FolderTree className="size-5" /> Revision {p.revision} · {p.investigations} investigations
            </Link>
            {records.error && <p className="text-sm text-muted-foreground">Recorded assessments unavailable.</p>}
            <ul className="ml-2 border-l">
              {p.content.investigations.map((item) => {
                const state = p.states.find((s) => s.key === item.key);
                const record = records.data?.investigations.find((i) => i.id === state?.investigation_id);
                return <PlanBranch key={item.key} plan={p} item={item} record={record} />;
              })}
            </ul>
          </>
        )}
      </Query>
    </Section>
  );
}

function PlanBranch({ plan, item, record }: {
  plan: PlanDetail;
  item: PlanDetail["content"]["investigations"][number];
  record?: Consolidation["investigations"][number];
}) {
  const key = `plan:${plan.id}:${item.key}`;
  const [open, setOpen] = useViewState<boolean>(key, false);
  return (
    <li className="relative pl-5 pt-3 before:absolute before:left-0 before:top-7 before:w-4 before:border-t">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <Toggle open={open} onChange={setOpen} className="text-base text-foreground wrap-anywhere">
          {preview(item.title)}
        </Toggle>
        <span className="text-sm text-muted-foreground">{label(item.status)} · {item.criteria.length} criteria</span>
        {record && <Link className="text-sm text-primary hover:underline" to={`/projects/${plan.project_id}/investigations/${record.id}`}>Investigation →</Link>}
      </div>
      {item.depends_on.length > 0 && (
        <p className="pl-5 text-sm text-muted-foreground">
          Depends on {item.depends_on.map((id) => plan.content.investigations.find((i) => i.key === id)?.title || id).join(", ")}
        </p>
      )}
      {open && (
        <div className="ml-2 max-w-[80ch] space-y-2 border-l py-2 pl-4">
          <p className="wrap-anywhere text-sm text-muted-foreground">{item.question}</p>
          {item.criteria.map((criterion) => {
            const c = record?.criteria.find((row) => row.id === criterion.id);
            return (
              <Disclosure key={criterion.id} id={`${key}:${criterion.id}`} title={
                <span className="flex flex-wrap items-center gap-2">
                  <ListChecks className="size-4 text-muted-foreground" />
                  {preview(c?.title || criterion.text)}
                  {c && <span className="text-sm text-muted-foreground">{label(c.status)}</span>}
                </span>
              }>
                <p>{criterion.text}</p>
                {!!c?.gaps.length && <h4 className="text-sm font-medium">Outstanding gaps</h4>}
                {!!c?.gaps.length && (
                  <ul aria-label="Outstanding gaps" className="list-disc space-y-1 pl-5 text-sm">
                    {c.gaps.map((gap, n) => <li key={n}>{gap}</li>)}
                  </ul>
                )}
                {!!c?.evidence_ids.length && <EvidenceButton ids={c.evidence_ids} />}
              </Disclosure>
            );
          })}
        </div>
      )}
    </li>
  );
}
