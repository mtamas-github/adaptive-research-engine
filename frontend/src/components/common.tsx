import * as React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Link } from "react-router-dom";
import { AlertTriangle, ChevronRight, Inbox, Loader2, ShieldAlert } from "lucide-react";
import { ApiError, type Authority, type ModelProfile } from "@/api/client";
import { cn, label, newKey, preview, usd } from "@/lib/utils";
import {
  Alert,
  Badge,
  Button,
  Card,
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  Field,
  Input,
  Skeleton,
  type Tone,
} from "./ui";

/* ------------------------------------------------------------------ layout */

export function PageHeader({
  title,
  description,
  actions,
  crumbs,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  crumbs?: { label: string; to?: string }[];
}) {
  return (
    <div className="mb-6 flex flex-col gap-3">
      {crumbs?.length ? (
        <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-sm text-muted-foreground">
          {crumbs.map((c, i) => (
            <React.Fragment key={i}>
              {i > 0 && <ChevronRight className="size-3" />}
              {c.to ? (
                <Link to={c.to} className="hover:text-foreground hover:underline max-w-[24ch] truncate">
                  {c.label}
                </Link>
              ) : (
                <span className="max-w-[40ch] truncate">{c.label}</span>
              )}
            </React.Fragment>
          ))}
        </nav>
      ) : null}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-[1_1_18rem]">
          <h1 className="text-2xl font-semibold tracking-tight wrap-anywhere">{title}</h1>
          {description ? <div className="mt-2 max-w-[78ch] text-base text-muted-foreground">{description}</div> : null}
        </div>
        {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
      </div>
    </div>
  );
}

export function Section({
  title,
  description,
  actions,
  children,
  className,
}: {
  title: React.ReactNode;
  description?: React.ReactNode;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <Card className={className}>
      <div className="flex flex-wrap items-start justify-between gap-3 px-4 pt-5 sm:px-6">
        <div className="min-w-0 wrap-anywhere">
          <h2 className="text-lg font-semibold">{title}</h2>
          {description ? <p className="mt-1 max-w-[80ch] text-sm leading-6 text-muted-foreground">{description}</p> : null}
        </div>
        {actions}
      </div>
      <div className="p-4 sm:px-6 sm:pb-6">{children}</div>
    </Card>
  );
}

export function Stat({ label: text, value, hint }: { label: string; value: React.ReactNode; hint?: React.ReactNode }) {
  return (
    <Card className="p-4">
      <div className="text-sm text-muted-foreground">{text}</div>
      <div className="mt-1 text-xl font-semibold tabular-nums">{value}</div>
      {hint ? <div className="mt-1 text-sm text-muted-foreground">{hint}</div> : null}
    </Card>
  );
}

export function KV({ items, className }: { items: [string, React.ReactNode][]; className?: string }) {
  return (
    <dl className={cn("grid grid-cols-[minmax(110px,max-content)_1fr] gap-x-4 gap-y-2 text-sm leading-6", className)}>
      {items.map(([k, v]) => (
        <React.Fragment key={k}>
          <dt className="text-sm text-muted-foreground">{k}</dt>
          <dd className="min-w-0 wrap-anywhere">{v ?? <Unavailable />}</dd>
        </React.Fragment>
      ))}
    </dl>
  );
}

/** The short name of an investigation: its title when it has one, else its question. */
export function invName(i: { title?: string | null; question: string }): string {
  return i.title || preview(i.question);
}

/** Prefer a recorded title. Keep the full question available on hover. */
export function InvestigationName({
  title,
  question,
  showQuestion = false,
  className,
}: {
  title?: string | null;
  question: string;
  showQuestion?: boolean;
  className?: string;
}) {
  return (
    <span className={cn("flex min-w-0 flex-col", className)} title={question}>
      <span className="font-medium wrap-anywhere">{invName({ title, question })}</span>
      {showQuestion ? <span className="line-clamp-1 text-sm font-normal text-muted-foreground">{question}</span> : null}
    </span>
  );
}

export function Unavailable({ text = "unavailable" }: { text?: string }) {
  return <span className="text-sm italic text-muted-foreground">{text}</span>;
}

export function Empty({ title, children, icon }: { title: string; children?: React.ReactNode; icon?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-center justify-center gap-2 px-4 py-6 text-center">
      <div className="text-muted-foreground">{icon ?? <Inbox className="size-6" />}</div>
      <div className="text-sm font-medium">{title}</div>
      {children ? <div className="max-w-md text-sm text-muted-foreground">{children}</div> : null}
    </div>
  );
}

export function Loading({ rows = 3 }: { rows?: number }) {
  return (
    <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => (
        <Skeleton key={i} className="h-10 w-full" />
      ))}
    </div>
  );
}

export function ErrorState({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error);
  const status = error instanceof ApiError ? error.status : null;
  return (
    <Alert tone="error" title={status === 404 ? "Not found" : "Could not load"}>
      {message}
    </Alert>
  );
}

export function Query<T>({
  q,
  children,
  rows,
}: {
  q: { data?: T; error: unknown; isLoading: boolean };
  children: (data: T) => React.ReactNode;
  rows?: number;
}) {
  if (q.isLoading) return <Loading rows={rows} />;
  if (q.error) return <ErrorState error={q.error} />;
  if (q.data === undefined) return null;
  return <>{children(q.data)}</>;
}

/* ------------------------------------------------------------------ states */

const LIFECYCLE: Record<string, Tone> = {
  pending: "blue",
  running: "violet",
  blocked: "amber",
  failed: "red",
  deferred: "neutral",
  completed: "green",
  cancelled: "neutral",
};
const COVERAGE: Record<string, Tone> = {
  sufficient: "green",
  partial: "amber",
  exhausted: "red",
  not_assessed: "neutral",
  awaiting_children: "violet",
};
const RUN_STATE: Record<string, Tone> = {
  running: "violet",
  waiting_on_child: "violet",
  interrupted: "amber",
  completed: "green",
  cancelled: "neutral",
  failed: "red",
};
const JOB: Record<string, Tone> = {
  queued: "blue",
  running: "violet",
  completed: "green",
  failed: "red",
  cancelled: "neutral",
  interrupted: "amber",
  paused: "amber",
};
const CRITERION: Record<string, Tone> = {
  answered: "green",
  sufficient: "green",
  partial: "amber",
  unanswered: "red",
  not_assessed: "neutral",
};
const VERIFY: Record<string, Tone> = { verified: "green", rejected: "red", unverified: "neutral" };
const PLAN: Record<string, Tone> = {
  draft: "blue",
  approved: "green",
  superseded: "neutral",
  discarded: "neutral",
  proposed: "blue",
  deferred: "neutral",
  rejected: "red",
};

function make(map: Record<string, Tone>, prefix?: string, title?: string) {
  return function StateBadge({ value, className }: { value: string | null | undefined; className?: string }) {
    if (!value) return <Unavailable text="—" />;
    return (
      <Badge tone={map[value] ?? "neutral"} className={className} title={title}>
        {prefix ? <span className="opacity-60">{prefix}</span> : null}
        {label(value)}
      </Badge>
    );
  };
}

/** One badge per dimension: none of these is a combined progress indicator. */
export const LifecycleBadge = make(LIFECYCLE, undefined, "Investigation lifecycle");
export const CoverageBadge = make(COVERAGE, "coverage", "Research coverage (derived from assessments)");
export const RunStateBadge = make(RUN_STATE, undefined, "Execution state");
export const JobBadge = make(JOB, "job", "Worker job state");
export const CriterionBadge = make(CRITERION, undefined, "Criterion assessment");
export const VerificationBadge = make(VERIFY, undefined, "Verifier verdict");
export const PlanBadge = make(PLAN);

export function StopBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <Unavailable text="—" />;
  const tone: Tone =
    value === "answered" || value === "sufficient"
      ? "green"
      : value.includes("cancel") || value === "superseded"
        ? "neutral"
        : value.includes("integrity") || value.includes("fail")
          ? "red"
          : "amber";
  return (
    <Badge tone={tone} title="Why research stopped">
      <span className="opacity-60">stop</span>
      {label(value)}
    </Badge>
  );
}

export function ReportBadge({ value }: { value: string | null | undefined }) {
  if (!value) return <Badge tone="neutral">no report</Badge>;
  const tone: Tone = value === "narrative" ? "green" : value.includes("partial") || value.includes("fallback") ? "amber" : "neutral";
  return (
    <Badge tone={tone} title="Report state as recorded">
      <span className="opacity-60">report</span>
      {label(value)}
    </Badge>
  );
}

export function Money({ value, className }: { value: string | number | null | undefined; className?: string }) {
  return <span className={cn("tabular-nums", className)}>{usd(value)}</span>;
}

/* ------------------------------------------------------------------ markdown */

/** Untrusted Markdown (reports, model output, source text): no raw HTML, safe links. */
export function Markdown({ children, className }: { children: string; className?: string }) {
  return (
    <div className={cn("prose-doc", className)}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        skipHtml
        urlTransform={(url) => (/^(https?:|mailto:|#)/i.test(url) ? url : "")}
        components={{
          a: ({ href, children: text }) => (
            <a href={href} target="_blank" rel="noopener noreferrer nofollow">
              {text}
            </a>
          ),
          table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
          img: ({ alt }) => <span className="text-muted-foreground">[image: {alt}]</span>,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
}

export function ExternalLink({ href, children }: { href: string; children?: React.ReactNode }) {
  const safe = /^https?:\/\//i.test(href);
  if (!safe) return <span>{children ?? href}</span>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" className="text-primary hover:underline wrap-anywhere">
      {children ?? href}
    </a>
  );
}

/* ------------------------------------------------------------------ notifications */

type Note = { id: number; tone: "success" | "error" | "info"; text: string };
const NotifyContext = React.createContext<(tone: Note["tone"], text: string) => void>(() => {});

export function NotifyProvider({ children }: { children: React.ReactNode }) {
  const [notes, setNotes] = React.useState<Note[]>([]);
  const notify = React.useCallback((tone: Note["tone"], text: string) => {
    const id = Date.now() + Math.random();
    setNotes((n) => [...n, { id, tone, text }]);
    window.setTimeout(() => setNotes((n) => n.filter((x) => x.id !== id)), tone === "error" ? 9000 : 4500);
  }, []);
  return (
    <NotifyContext.Provider value={notify}>
      {children}
      <div className="fixed bottom-4 right-4 z-[60] flex w-96 max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
        {notes.map((n) => (
          <Alert key={n.id} tone={n.tone === "info" ? "info" : n.tone} className="shadow-lg">
            {n.text}
          </Alert>
        ))}
      </div>
    </NotifyContext.Provider>
  );
}

export function useNotify() {
  return React.useContext(NotifyContext);
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/* ------------------------------------------------------------------ spending authority */

/**
 * The only way to submit paid work: the person sees the cap, explicitly allows paid
 * calls and approves any approval-required model. One idempotency key per opening,
 * so double clicks never create a second submission.
 */
export function AuthorityDialog({
  open,
  onOpenChange,
  title,
  description,
  cap,
  capEditable = false,
  capLabel = "Hard cap (USD)",
  models,
  busy,
  error,
  children,
  confirm = "Authorise and submit",
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: React.ReactNode;
  cap?: string | null;
  capEditable?: boolean;
  capLabel?: string;
  models: ModelProfile[];
  busy?: boolean;
  error?: string | null;
  children?: React.ReactNode;
  confirm?: string;
  onSubmit: (authority: Authority, idempotencyKey: string) => void;
}) {
  const [allow, setAllow] = React.useState(false);
  const [approved, setApproved] = React.useState<string[]>([]);
  const [amount, setAmount] = React.useState(cap ?? "");
  const key = React.useRef(newKey());
  React.useEffect(() => {
    if (open) {
      key.current = newKey();
      setAllow(false);
      setApproved([]);
      setAmount(cap ?? "");
    }
  }, [open, cap]);
  const needs = models.filter((m) => m.requires_approval);
  const valid = allow && (!capEditable || Number(amount) > 0);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader title={title} description={description} />
        {children}
        {capEditable ? (
          <Field label={capLabel} hint="A ceiling, not an estimate: execution stops before exceeding it.">
            <Input type="number" min="0.01" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} />
          </Field>
        ) : cap ? (
          <div className="rounded-md border bg-muted/50 px-3 py-2 text-sm">
            {capLabel}: <span className="font-semibold tabular-nums">{usd(cap)}</span>
          </div>
        ) : null}
        {needs.length ? (
          <div className="flex flex-col gap-1.5">
            <div className="text-xs font-medium">Models that need explicit approval</div>
            {needs.map((m) => (
              <label key={m.name} className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={approved.includes(m.name)}
                  onChange={(e) =>
                    setApproved((a) => (e.target.checked ? [...a, m.name] : a.filter((x) => x !== m.name)))
                  }
                />
                <span className="font-mono text-xs">{m.name}</span>
                <span className="text-xs text-muted-foreground">
                  {m.provider} · {m.model}
                </span>
              </label>
            ))}
            <p className="text-[11px] text-muted-foreground">Approve only profiles this execution should be allowed to use.</p>
          </div>
        ) : null}
        <label className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/50 dark:text-amber-100">
          <input type="checkbox" className="mt-0.5" checked={allow} onChange={(e) => setAllow(e.target.checked)} />
          <span>
            <ShieldAlert className="mr-1 inline size-4" />I authorise paid provider calls within this cap. Approval of a plan alone never
            authorises spending.
          </span>
        </label>
        {error ? <Alert tone="error">{error}</Alert> : null}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            Cancel
          </Button>
          <Button
            disabled={!valid || busy}
            onClick={() =>
              onSubmit(
                {
                  allow_paid: allow,
                  approved_models: approved,
                  ...(capEditable ? { max_usd: amount } : {}),
                },
                key.current,
              )
            }
          >
            {busy ? <Loader2 className="animate-spin" /> : null}
            {confirm}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function Confirm({
  open,
  onOpenChange,
  title,
  description,
  confirm,
  destructive,
  busy,
  onConfirm,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: React.ReactNode;
  confirm: string;
  destructive?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  children?: React.ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader title={title} description={description} />
        {children}
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={busy}>
            Back
          </Button>
          <Button variant={destructive ? "destructive" : "default"} onClick={onConfirm} disabled={busy}>
            {busy ? <Loader2 className="animate-spin" /> : destructive ? <AlertTriangle /> : null}
            {confirm}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
