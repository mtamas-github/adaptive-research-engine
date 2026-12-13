import { Link } from "react-router-dom";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Bars, countRows } from "@/components/charts";
import { useViewState } from "@/components/reading";
import { useProjectMetrics, useResources } from "@/api/hooks";
import { Empty, InvestigationName, KV, Money, Query, Section, Stat, Unavailable } from "@/components/common";
import { Badge, Button, Table, TBody, TD, TH, THead, TR } from "@/components/ui";
import { label, preview, short, usd, when } from "@/lib/utils";

/** One measure, one hue: magnitude bars sorted descending, with a hover tooltip and a table view. */
function SpendBars({ data, id }: { data: { name: string; value: number }[]; id: string }) {
  const [table, setTable] = useViewState<boolean>(`table:${id}`, false);
  const rows = data.filter((d) => d.value > 0).sort((a, b) => b.value - a.value);
  if (!rows.length) return <Empty title="Nothing recorded" />;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex justify-end">
        <Button size="sm" variant="ghost" onClick={() => setTable(!table)}>
          {table ? "Chart" : "Table"}
        </Button>
      </div>
      {table ? (
        <Table>
          <TBody>
            {rows.map((r) => (
              <TR key={r.name}>
                <TD className="text-sm">{label(r.name)}</TD>
                <TD className="text-right text-sm">
                  <Money value={r.value} />
                </TD>
              </TR>
            ))}
          </TBody>
        </Table>
      ) : (
        <div style={{ height: Math.max(120, rows.length * 36 + 30) }}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={rows} layout="vertical" margin={{ top: 0, right: 78, bottom: 0, left: 0 }} barCategoryGap={2}>
              <CartesianGrid horizontal={false} stroke="var(--border)" strokeDasharray="2 4" />
              <XAxis type="number" tickFormatter={(v: number) => usd(v, 0)} tick={{ fontSize: 14, fill: "var(--muted-foreground)" }} axisLine={false} tickLine={false} />
              <YAxis
                type="category"
                dataKey="name"
                width={110}
                tickFormatter={(v: string) => label(v)}
                tick={{ fontSize: 14, fill: "var(--foreground)" }}
                axisLine={false}
                tickLine={false}
              />
              <Tooltip
                cursor={{ fill: "var(--muted)" }}
                formatter={(v) => [usd(Number(v)), "Recorded"]}
                labelFormatter={(l) => label(String(l))}
                contentStyle={{ background: "var(--card)", border: "1px solid var(--border)", borderRadius: 6, fontSize: 14, color: "var(--foreground)" }}
              />
              <Bar
                dataKey="value"
                fill="var(--primary)"
                radius={[0, 4, 4, 0]}
                maxBarSize={18}
                isAnimationActive={false}
                label={{ position: "right", fontSize: 14, fill: "var(--muted-foreground)", formatter: (v: unknown) => usd(Number(v)) }}
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

const toBars = (m: Record<string, string> | undefined) => Object.entries(m ?? {}).map(([name, v]) => ({ name, value: Number(v) }));

export function ResourcesTab({ pid }: { pid: string }) {
  const q = useResources(pid);
  const metrics = useProjectMetrics(pid);
  return (
    <Query q={q} rows={6}>
      {(r) => {
        const summary = r.budget_summary as Record<string, unknown>;
        return (
          <div className="flex flex-col gap-5">
            <p className="text-sm text-muted-foreground">
              Recorded provider usage only. Each usage row is counted once; programme totals include their children by lineage. Nothing is
              estimated where no record exists.
            </p>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              <Stat label="Total recorded" value={<Money value={r.total_usd} />} hint={`${r.usage_rows} usage rows`} />
              <Stat label="Provider-reported" value={<Money value={r.reported_usd} />} />
              <Stat label="Estimated" value={<Money value={r.estimated_usd} />} hint="Where providers report no cost" />
              <Stat label="Interrupted-call charges" value={<Money value={r.interrupted_charges_usd} />} hint="Charged at their bounds" />
            </div>
            <Section title="Agent dispatches" description="Recorded attempts by role, including searches and fetches.">
              <Query q={metrics}>{(m) => <Bars id="dispatches" rows={countRows(m.dispatches).sort((a,b) => b.value - a.value)} />}</Query>
            </Section>
            <div className="grid gap-5 xl:grid-cols-2">
              <Section title="By agent">
                <SpendBars id="agent" data={toBars(r.by.agent)} />
              </Section>
              <Section title="By model">
                <SpendBars id="model" data={toBars(r.by.model)} />
              </Section>
              <Section title="By provider">
                <SpendBars id="provider" data={toBars(r.by.provider)} />
              </Section>
              <Section title="By run kind">
                <SpendBars id="run_kind" data={toBars(r.by.run_kind)} />
              </Section>
            </div>
            <div className="grid gap-5 xl:grid-cols-2">
              <Section title="Spend by investigation" description="Own spend, excluding child runs.">
                <Bars id="investigation-cost" format={usd} rows={r.investigations.map((i) => ({
                  key: i.id, name: i.title || i.question, value: Number(i.own_usd), to: `/projects/${pid}/investigations/${i.id}`,
                })).sort((a, b) => b.value - a.value)} />
              </Section>
              <Section title="Spend by run">
                <Bars id="run-cost" format={usd} rows={r.runs.map((run) => ({
                  key: run.id, name: `${short(run.id)} · ${preview(run.question || label(run.kind), 42)}`, value: Number(run.total), to: `/runs/${run.id}`,
                })).sort((a, b) => b.value - a.value)} />
              </Section>
            </div>
            <Section title="By investigation" description="Own spend, spend of programme children, and the programme total.">
              <Table>
                <THead>
                  <TR>
                    <TH>Investigation</TH>
                    <TH>Role</TH>
                    <TH>Runs</TH>
                    <TH className="text-right">Own</TH>
                    <TH className="text-right">Children</TH>
                    <TH className="text-right">Programme total</TH>
                  </TR>
                </THead>
                <TBody>
                  {r.investigations.map((i) => (
                    <TR key={i.id}>
                      <TD className="max-w-xl">
                        <Link to={`/projects/${pid}/investigations/${i.id}`} className="hover:underline">
                          <InvestigationName title={i.title} question={i.question} />
                        </Link>
                      </TD>
                      <TD>{i.role ? <Badge tone="outline">{i.role}</Badge> : "—"}</TD>
                      <TD className="tabular-nums">{i.runs}</TD>
                      <TD className="text-right">
                        <Money value={i.own_usd} />
                      </TD>
                      <TD className="text-right">
                        <Money value={i.children_usd} />
                      </TD>
                      <TD className="text-right">{i.programme_total_usd ? <Money value={i.programme_total_usd} /> : <Unavailable text="—" />}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </Section>
            <Section title="By run">
              <Table>
                <THead>
                  <TR>
                    <TH>Run</TH>
                    <TH>Kind</TH>
                    <TH>Status</TH>
                    <TH>Started</TH>
                    <TH className="text-right">Reported</TH>
                    <TH className="text-right">Estimated</TH>
                    <TH className="text-right">Total</TH>
                  </TR>
                </THead>
                <TBody>
                  {r.runs.map((x) => (
                    <TR key={x.id}>
                      <TD className="max-w-md">
                        <Link to={`/runs/${x.id}`} className="line-clamp-1 hover:underline">
                          {x.question || short(x.id)}
                        </Link>
                      </TD>
                      <TD>
                        <Badge tone="outline">{x.kind}</Badge>
                      </TD>
                      <TD className="text-sm">{x.status}</TD>
                      <TD className="whitespace-nowrap text-sm text-muted-foreground">{when(x.started_at)}</TD>
                      <TD className="text-right text-sm">
                        <Money value={x.reported} />
                      </TD>
                      <TD className="text-right text-sm">
                        <Money value={x.estimated} />
                      </TD>
                      <TD className="text-right">
                        <Money value={x.total} />
                      </TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </Section>
            <Section title="Budget ledger reconciliation" description="The engine's own financial summary for the project, for comparison with the totals above.">
              <KV
                items={[
                  ["Confirmed expenditure", usd(String(summary.confirmed_expenditure ?? ""))],
                  ["Estimated expenditure", usd(String(summary.estimated_expenditure ?? ""))],
                  ["Unreconciled exposure", usd(String(summary.unreconciled_exposure ?? ""))],
                  ["Total exposure", usd(String(summary.total_exposure ?? ""))],
                  ["Approved budget", summary.approved_budget ? usd(String(summary.approved_budget)) : <Unavailable text="none" />],
                ]}
              />
            </Section>
          </div>
        );
      }}
    </Query>
  );
}
