import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { ProjectMetrics } from "@/api/client";
import { useProjectMetrics } from "@/api/hooks";
import { label } from "@/lib/utils";
import { Query, Section } from "./common";
import { Bars } from "./charts";
import { Toggle, useViewState } from "./reading";
import { Table, TBody, TD, TH, THead, TR } from "./ui";

const series = [
  ["documents", "Source documents", "var(--primary)"],
  ["claims", "Claims", "var(--color-teal-500)"],
  ["verified", "Verified findings", "var(--color-amber-500)"],
] as const;

export function growth(activity: ProjectMetrics["activity"]) {
  let documents = 0, claims = 0, verified = 0;
  return activity.map((day) => {
    documents += day.documents;
    claims += day.claims;
    verified += day.verified;
    return { date: day.date, documents, claims, verified };
  });
}

export function EvidenceGrowth({ pid }: { pid: string }) {
  const q = useProjectMetrics(pid);
  const [table, setTable] = useViewState<boolean>("growth-table", false);
  return (
    <Section title="Evidence growth" description="Cumulative counts by creation date (UTC), using current verification verdicts."
      actions={<Toggle open={table} onChange={setTable}>{table ? "Chart" : "Daily totals"}</Toggle>}>
      <Query q={q}>
        {(metrics) => {
          const days = growth(metrics.activity);
          const last = days.at(-1);
          const conflicts = Object.entries(metrics.contradictions);
          return (
            <div className="space-y-4">
              {!last ? <p className="text-sm text-muted-foreground">No evidence activity recorded.</p> : table ? (
                <div className="max-h-72 overflow-auto">
                  <Table>
                    <THead><TR><TH>Date</TH>{series.map(([k, name]) => <TH key={k}>{name}</TH>)}</TR></THead>
                    <TBody>
                      {days.map((row) => <TR key={row.date}><TD>{row.date}</TD>{series.map(([k]) => <TD key={k}>{row[k]}</TD>)}</TR>)}
                    </TBody>
                  </Table>
                </div>
              ) : days.length === 1 ? (
                <>
                  <p className="text-sm text-muted-foreground">{last.date}</p>
                  <Bars id="evidence" rows={series.map(([key, name]) => ({ key, name, value: last[key] }))} />
                </>
              ) : (
                <>
                  <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
                    {series.map(([k, name, color]) => (
                      <span key={k} className="inline-flex items-center gap-2">
                        <span className="size-3 rounded-sm" style={{ background: color }} />{name} · {last[k].toLocaleString()}
                      </span>
                    ))}
                  </div>
                  <div className="h-48">
                    <ResponsiveContainer>
                      <LineChart data={days.map((d) => ({ ...d, time: Date.parse(d.date) }))} margin={{ top: 6, right: 12 }}>
                        <CartesianGrid stroke="var(--border)" vertical={false} strokeDasharray="3 4" />
                        <XAxis dataKey="time" type="number" domain={["dataMin", "dataMax"]} ticks={days.map((d) => Date.parse(d.date))}
                          minTickGap={38} tickFormatter={(v) => new Date(v).toISOString().slice(0, 10)}
                          tick={{ fontSize: 14, fill: "var(--muted-foreground)" }} tickLine={false} axisLine={false} />
                        <YAxis allowDecimals={false} width={50} tick={{ fontSize: 14, fill: "var(--muted-foreground)" }} tickLine={false} axisLine={false} />
                        <Tooltip labelFormatter={(v) => new Date(Number(v)).toISOString().slice(0, 10)}
                          contentStyle={{ background: "var(--card)", borderColor: "var(--border)", fontSize: 14 }} />
                        {series.map(([key, name, color]) => <Line key={key} name={name} type="stepAfter" dataKey={key} stroke={color}
                          strokeWidth={2.5} dot={days.length < 12} isAnimationActive={false} />)}
                      </LineChart>
                    </ResponsiveContainer>
                  </div>
                </>
              )}
              <p className="text-sm text-muted-foreground">
                Contradictions · {conflicts.map(([status, n]) => `${n} ${label(status)}`).join(" · ") || "none recorded"}
              </p>
            </div>
          );
        }}
      </Query>
    </Section>
  );
}
