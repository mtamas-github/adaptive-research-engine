import * as React from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ChevronLeft } from "lucide-react";
import type { EvidenceDetail } from "@/api/client";
import { useEvidence } from "@/api/hooks";
import { cn, label, short, when } from "@/lib/utils";
import { ExternalLink, KV, PageHeader, Query, Section, Unavailable, VerificationBadge } from "./common";
import { Button, Dialog, DialogHeader, DialogTrigger, Select, SheetContent } from "./ui";

export function EvidenceButton({ ids }: { ids: string[] }) {
  return (
    <Dialog>
      <DialogTrigger className="text-sm font-medium text-primary hover:underline">
        Evidence{ids.length > 1 && ` (${ids.length})`}
      </DialogTrigger>
      <SheetContent>
        <DialogHeader title="Evidence" />
        <EvidencePanel ids={ids} />
      </SheetContent>
    </Dialog>
  );
}

// Mounted only while the sheet is open. Load one citation at a time.
function EvidencePanel({ ids }: { ids: string[] }) {
  const [selected, setSelected] = React.useState(ids[0]);
  const id = ids.includes(selected) ? selected : ids[0];
  const q = useEvidence(id);
  return (
    <>
      <div className="flex flex-wrap items-center gap-4">
        {ids.length > 1 && (
          <Select value={id} onChange={(e) => setSelected(e.target.value)} aria-label="Cited evidence">
            {ids.map((value, i) => <option key={value} value={value}>Evidence {i + 1} · {short(value)}</option>)}
          </Select>
        )}
        <Link to={`/evidence/${id}`} className="text-sm text-primary hover:underline">Open full page</Link>
      </div>
      <Query q={q}>{(e) => <EvidenceView e={e} />}</Query>
    </>
  );
}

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

function EvidenceView({ e, back }: { e: EvidenceDetail; back?: () => void }) {
  const verdict = (e.verdict ?? {}) as Record<string, unknown>;
  const passage = (e.passage ?? {}) as Record<string, unknown>;
  const document = (e.document ?? {}) as Record<string, unknown>;
  const source = e.source_detail as Record<string, unknown>;
  return (
    <div className="flex min-w-0 flex-col gap-6 wrap-anywhere">
      {back && (
        <PageHeader title="Evidence" actions={<Button variant="outline" size="sm" onClick={back}><ChevronLeft /> Back</Button>} />
      )}
      <div className="space-y-3">
        <p className="max-w-[76ch] text-base">{e.text}</p>
        <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
          <VerificationBadge value={e.verification} />
          <span>{label(e.kind)} · {label(e.stance)}</span>
          <span>Evidence {short(e.evidence_id)}</span>
        </div>
      </div>
      <div className={cn("grid min-w-0 gap-6", back && "xl:grid-cols-[3fr_2fr]")}>
        <div className="flex min-w-0 flex-col gap-6">
          <Section title="Source passage" description={`${e.locator} · extracted by ${label(e.extraction_method)}`}>
            {passage.text ? (
              <blockquote className="whitespace-pre-wrap border-l-4 pl-4 text-base leading-7">{String(passage.text)}</blockquote>
            ) : (
              <Unavailable text="passage not stored" />
            )}
            {e.excerpt && e.excerpt !== passage.text ? (
              <div className="mt-3 text-sm">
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
        <div className="flex min-w-0 flex-col gap-6">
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
    </div>
  );
}
