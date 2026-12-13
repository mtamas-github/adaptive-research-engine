import { Link } from "react-router-dom";
import type { Finding, Gap } from "@/api/client";
import { label, preview } from "@/lib/utils";
import { ExternalLink, VerificationBadge } from "./common";
import { EvidenceButton } from "./evidence";
import { Toggle, useViewState } from "./reading";

export function FindingRow({ finding: f, showVerdict = true }: { finding: Finding; showVerdict?: boolean }) {
  const [open, setOpen] = useViewState<boolean>(`finding:${f.evidence_id}`, false);
  const source = f.source.publisher || f.source.title || f.source.url;
  return (
    <li className="space-y-2 py-4 first:pt-1 wrap-anywhere">
      <Toggle open={open} onChange={setOpen} className="max-w-[82ch] items-start gap-2 text-base font-normal text-foreground [&_svg]:mt-1">
        {open ? f.text : preview(f.text, 190)}
      </Toggle>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 pl-6 text-sm text-muted-foreground">
        {showVerdict && <VerificationBadge value={f.verification} />}
        <ExternalLink href={f.source.url}>{open ? source : preview(source, 60)}</ExternalLink>
        {f.time_period && <span>{f.time_period}</span>}
        <EvidenceButton ids={[f.evidence_id]} />
      </div>
      {open && (
        <div className="max-w-[80ch] space-y-3 py-2 pl-6">
          <p className="text-sm text-muted-foreground">{[f.kind, f.stance, f.jurisdiction, f.units].filter(Boolean).join(" · ")}</p>
          {f.excerpt && <blockquote className="whitespace-pre-wrap border-l-2 pl-4">{f.excerpt}</blockquote>}
        </div>
      )}
    </li>
  );
}

export function GapRow({ gap: g, scope, investigation, showStatus = true }: {
  gap: Gap;
  scope: string;
  investigation?: { to: string; name: string };
  showStatus?: boolean;
}) {
  const [open, setOpen] = useViewState<boolean>(`gap:${scope}:${g.id}`, false);
  return (
    <li className="space-y-2 py-4 first:pt-1 wrap-anywhere">
      <Toggle open={open} onChange={setOpen} className="max-w-[82ch] items-start gap-2 text-base font-normal text-foreground [&_svg]:mt-1">
        {open ? g.text : preview(g.text, 175)}
      </Toggle>
      <div className="flex flex-wrap items-center gap-x-4 pl-6 text-sm text-muted-foreground">
        {investigation && <Link className="text-primary hover:underline" to={investigation.to}>{preview(investigation.name)}</Link>}
        {showStatus && <span>{label(g.status)}</span>}
      </div>
      {open && (
        <div className="max-w-[80ch] space-y-2 pl-6">
          {g.reason && <p>{g.reason}</p>}
          <p className="text-sm text-muted-foreground">
            {g.id} · Criterion {g.criterion_id ?? "—"} · Attempts {g.attempts ?? "—"} · Evidence {g.evidence ?? "—"}
            {g.disposition && ` · ${label(g.disposition)}`}
          </p>
          {g.queued_searches.length > 0 && <p className="text-sm">Queued searches · {g.queued_searches.join(" · ")}</p>}
          {g.queued_links.map((url) => <div className="text-sm" key={url}><ExternalLink href={url} /></div>)}
        </div>
      )}
    </li>
  );
}
