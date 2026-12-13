import * as React from "react";
import { Link } from "react-router-dom";
import { AlertOctagon, CircleHelp, FileWarning, PauseCircle, ShieldOff, TimerOff } from "lucide-react";
import { api, type JobOut, type ReviewItem } from "@/api/client";
import { useCommand, useModels, useReviews } from "@/api/hooks";
import { AuthorityDialog, Confirm, Empty, errorText, PageHeader, Query, Section, useNotify } from "@/components/common";
import { Badge, Button, Field, Input, Select } from "@/components/ui";
import { label, short, when } from "@/lib/utils";

const GROUPS: { title: string; description: string; types: (t: string) => boolean; icon: React.ReactNode }[] = [
  {
    title: "Proposals and blocked investigations",
    description: "Child investigations proposed by a programme, and investigations a person or the engine blocked.",
    types: (t) => t === "proposal" || t.startsWith("blocked_"),
    icon: <CircleHelp className="size-4" />,
  },
  {
    title: "Interrupted and paused work",
    description: "Executions with no live driver, interrupted jobs and paused plan executions. Nothing is retried automatically.",
    types: (t) => ["interrupted_run", "interrupted_job", "paused_plan_execution"].includes(t),
    icon: <PauseCircle className="size-4" />,
  },
  {
    title: "Integrity reviews",
    description: "Runs whose outcome recorded a reason for human review.",
    types: (t) => t === "integrity_failure",
    icon: <AlertOctagon className="size-4" />,
  },
  {
    title: "Ready to close",
    description: "Investigations whose coverage may be enough; closing is a person's decision.",
    types: (t) => t === "ready_to_close",
    icon: <TimerOff className="size-4" />,
  },
  {
    title: "Source access",
    description: "Sources that were denied by permissions or robots.txt, or were unreadable. Informational: access restrictions are respected, never bypassed.",
    types: (t) => t === "source_access",
    icon: <ShieldOff className="size-4" />,
  },
];

export function ReviewsPage() {
  const reviews = useReviews();
  const [project, setProject] = React.useState("");
  return (
    <>
      <PageHeader title="Review inbox" description="Decisions that wait for a person. Each item names what happened and what you can do." />
      <Query q={reviews}>
        {(r) => {
          const projects = Array.from(new Map(r.items.map((i) => [i.project_id, i.project ?? short(i.project_id)])).entries());
          const items = r.items.filter((i) => !project || i.project_id === project);
          return (
            <div className="flex flex-col gap-5">
              {projects.length > 1 ? (
                <Select value={project} onChange={(e) => setProject(e.target.value)} className="w-72" aria-label="Project">
                  <option value="">All projects</option>
                  {projects.map(([id, name]) => (
                    <option key={id} value={id}>
                      {name}
                    </option>
                  ))}
                </Select>
              ) : null}
              {!items.length ? <Empty title="Nothing waits for review" /> : null}
              {GROUPS.map((g) => {
                const rows = items.filter((i) => g.types(i.type));
                if (!rows.length) return null;
                return (
                  <Section
                    key={g.title}
                    title={
                      <span className="flex items-center gap-2">
                        {g.icon} {g.title} <Badge>{rows.length}</Badge>
                      </span>
                    }
                    description={g.description}
                  >
                    <div className="flex flex-col divide-y">
                      {rows.map((item, i) => (
                        <ReviewRow key={`${item.type}-${item.investigation_id ?? item.run_id ?? item.job_id ?? item.title}-${i}`} item={item} />
                      ))}
                    </div>
                  </Section>
                );
              })}
              {r.historical.length ? (
                <Section title="Historical review items" description="Recorded by earlier versions of the engine; shown for reference.">
                  <div className="flex flex-col divide-y">
                    {r.historical.map((h, i) => (
                      <div key={i} className="py-2 text-sm">
                        <div>{String(h.review_key ?? h.id)}</div>
                        <div className="text-xs text-muted-foreground">
                          {String(h.project ?? "")} · {String(h.status ?? "")} · {when(String(h.created_at ?? ""))}
                        </div>
                      </div>
                    ))}
                  </div>
                </Section>
              ) : null}
            </div>
          );
        }}
      </Query>
    </>
  );
}

function ReviewRow({ item }: { item: ReviewItem }) {
  const notify = useNotify();
  const models = useModels();
  const [dialog, setDialog] = React.useState<string | null>(null);
  const [amount, setAmount] = React.useState(String((item.context as Record<string, unknown>).max_usd ?? "1"));
  const investigate = useCommand((p: { action: string; body: object }) => api.post(`/investigations/${item.investigation_id}/actions/${p.action}`, p.body));
  const cancelRun = useCommand(() => api.post(`/runs/${item.run_id}/cancel`));
  const cancelJob = useCommand(() => api.post<JobOut>(`/jobs/${item.job_id}/cancel`));
  const resume = useCommand((body: object) => api.post<JobOut>(`/runs/${item.run_id}/resume`, body));
  const cont = useCommand((body: object) => api.post<JobOut>(`/jobs/${item.job_id}/continue`, body));
  const done = (text: string) => ({
    onSuccess: () => {
      notify("success", text);
      setDialog(null);
    },
    onError: (e: unknown) => notify("error", errorText(e)),
  });
  const target = item.investigation_id
    ? `/projects/${item.project_id}/investigations/${item.investigation_id}`
    : item.run_id
      ? `/runs/${item.run_id}`
      : null;
  return (
    <div className="flex flex-wrap items-start gap-3 py-3">
      <FileWarning className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="outline">{label(item.type)}</Badge>
          {target ? (
            <Link to={target} className="line-clamp-2 text-sm hover:underline">
              {item.title}
            </Link>
          ) : (
            <span className="text-sm">{item.title}</span>
          )}
        </div>
        {item.reason ? <div className="mt-0.5 text-xs text-muted-foreground">{item.reason}</div> : null}
        <div className="mt-0.5 text-[11px] text-muted-foreground">
          {item.project}
          {Object.entries(item.context)
            .filter(([, v]) => typeof v !== "object")
            .map(([k, v]) => ` · ${label(k)} ${String(v)}`)}
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {item.actions.map((a) => (
          <Button key={a} size="sm" variant={a === "cancel" || a === "reject" ? "outline" : a === "defer" ? "ghost" : "default"} onClick={() => setDialog(a)}>
            {label(a)}
          </Button>
        ))}
      </div>
      {item.investigation_id ? (
        <>
          <Confirm
            open={dialog === "approve"}
            onOpenChange={(o) => !o && setDialog(null)}
            title="Approve proposed investigation"
            description="Records the amount this child investigation may use when its programme next runs. No research starts now."
            confirm="Approve"
            busy={investigate.isPending}
            onConfirm={() => investigate.mutate({ action: "approve", body: { usd: amount } }, done("Proposal approved"))}
          >
            <Field label="Authorised amount (USD)">
              <Input type="number" min="0.01" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} />
            </Field>
          </Confirm>
          {(["reject", "defer", "close", "reopen"] as const).map((a) => (
            <Confirm
              key={a}
              open={dialog === a}
              onOpenChange={(o) => !o && setDialog(null)}
              title={`${label(a)} investigation`}
              description={a === "close" ? "Closes the investigation at its current coverage. Its evidence is kept." : "The investigation and its history are kept."}
              confirm={label(a)}
              destructive={a === "reject"}
              busy={investigate.isPending}
              onConfirm={() => investigate.mutate({ action: a, body: {} }, done(`Investigation ${a}`))}
            />
          ))}
        </>
      ) : null}
      <Confirm
        open={dialog === "cancel"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Cancel"
        description="Cancels through the engine's cancellation path. Unsettled calls are charged at their bounds."
        confirm="Cancel"
        destructive
        busy={cancelRun.isPending || cancelJob.isPending}
        onConfirm={() => (item.job_id ? cancelJob.mutate(undefined, done("Cancelled")) : cancelRun.mutate(undefined, done("Run cancelled")))}
      />
      <AuthorityDialog
        open={dialog === "resume"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Resume interrupted run"
        description="Continues the same run with its frozen brief. Only runs started from the dashboard can be resumed here; others show the CLI command."
        models={models.data ?? []}
        busy={resume.isPending}
        error={resume.error ? errorText(resume.error) : null}
        onSubmit={(authority, key) => resume.mutate({ authority, idempotency_key: key }, done("Resume queued"))}
      />
      <AuthorityDialog
        open={dialog === "continue"}
        onOpenChange={(o) => !o && setDialog(null)}
        title="Continue plan execution"
        description="Fresh authority is required. The aggregate cap may be raised but not lowered below what is committed."
        cap={String((item.context as Record<string, unknown>).committed_usd ?? "")}
        capEditable
        capLabel="Aggregate cap (USD)"
        models={models.data ?? []}
        busy={cont.isPending}
        error={cont.error ? errorText(cont.error) : null}
        onSubmit={(authority, key) => cont.mutate({ authority, idempotency_key: key }, done("Plan execution continued"))}
      />
    </div>
  );
}

