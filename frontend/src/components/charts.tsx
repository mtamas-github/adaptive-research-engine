import { Link } from "react-router-dom";
import type { InvestigationSummary } from "@/api/client";
import { cn, label, preview } from "@/lib/utils";
import { Toggle, useViewState } from "./reading";

export type Counts = Record<string, number>;

export function countsOf(values: string[]): Counts {
  const counts: Counts = Object.create(null);
  for (const value of values) counts[value] = (counts[value] ?? 0) + 1;
  return counts;
}

export function investigationStage(i: InvestigationSummary) {
  if (i.lifecycle === "blocked" && i.blocked_reason === "proposal") return "awaiting_approval";
  if (i.lifecycle === "pending" && i.executions === 0) return "not_started";
  return i.lifecycle;
}

const tones: Record<string, string> = {
  answered: "bg-primary", sufficient: "bg-primary", verified: "bg-primary", completed: "bg-primary",
  partial: "bg-blue-400", running: "bg-blue-400", pending: "bg-sky-400", open: "bg-sky-500",
  unanswered: "bg-amber-400", awaiting_input: "bg-amber-400", awaiting_approval: "bg-amber-500",
  blocked: "bg-rose-500", rejected: "bg-rose-500", failed: "bg-rose-500",
  exhausted: "bg-orange-500", closed: "bg-teal-500", deferred: "bg-violet-400",
  not_assessed: "bg-slate-300 dark:bg-slate-600",
};
const tone = (key: string) => tones[key] ?? "bg-slate-400";

export function Distribution({ counts, name }: { counts: Counts; name: string }) {
  const entries = Object.entries(counts).filter(([, n]) => n > 0);
  const total = entries.reduce((sum, [, n]) => sum + n, 0);
  if (!total) return <p className="text-sm text-muted-foreground">No {name.toLowerCase()} recorded</p>;
  return (
    <div className="space-y-2" aria-label={name} role="group">
      <div className="flex h-3 overflow-hidden rounded-sm bg-muted" aria-hidden>
        {entries.map(([key, n]) => (
          <div key={key} className={tone(key)} style={{ width: `${100 * n / total}%` }} />
        ))}
      </div>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
        {entries.map(([key, n]) => (
          <span key={key} className="inline-flex items-center gap-1.5">
            <span className={cn("size-2.5 rounded-sm", tone(key))} />
            {n} {label(key)}
          </span>
        ))}
      </div>
    </div>
  );
}

export type BarRow = { key: string; name: string; value: number; to?: string };

export function Bars({ rows, id, format = (n) => n.toLocaleString(), limit = 6 }: {
  rows: BarRow[];
  id: string;
  format?: (n: number) => string;
  limit?: number;
}) {
  const [all, setAll] = useViewState<boolean>(`bars:${id}`, false);
  const max = Math.max(0, ...rows.map((r) => r.value));
  if (!rows.length) return <p className="text-sm text-muted-foreground">No activity recorded</p>;
  return (
    <div className="@container">
      <ul className="space-y-3 text-sm">
        {(all ? rows : rows.slice(0, limit)).map(({ name, key, value, to }) => (
          <li key={key} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 @sm:grid-cols-[minmax(7rem,34%)_1fr_auto]">
            <span title={name} className="wrap-anywhere">
              {to ? <Link className="text-primary hover:underline" to={to}>{preview(name, 56)}</Link> : name}
            </span>
            <span className="col-span-full row-start-2 h-3 overflow-hidden rounded-sm bg-muted @sm:col-span-1 @sm:row-auto" aria-hidden>
              <span className="block h-full rounded-sm bg-primary" style={{ width: max ? `${100 * value / max}%` : 0 }} />
            </span>
            <span className="min-w-7 text-right font-medium tabular-nums">{format(value)}</span>
          </li>
        ))}
      </ul>
      {rows.length > limit && <Toggle className="mt-3" open={all} onChange={setAll}>{all ? "Show fewer" : `Show all ${rows.length}`}</Toggle>}
    </div>
  );
}

export function countRows(counts: Counts): BarRow[] {
  return Object.entries(counts).map(([key, value]) => ({ key, name: label(key), value }));
}
