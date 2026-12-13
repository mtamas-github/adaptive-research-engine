import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Download, FileCode2, FileText, Folder, FolderOpen, PanelLeft, Search } from "lucide-react";
import { downloadFile, type DocumentOut } from "@/api/client";
import { useDocument, useDocuments } from "@/api/hooks";
import { Empty, ErrorState, KV, Loading, Markdown, Query, ReportBadge, Unavailable } from "@/components/common";
import { Alert, Badge, Button, Card, Dialog, DialogHeader, DialogTrigger, Input, Select, SheetContent } from "@/components/ui";
import { Toggle, useViewState } from "@/components/reading";
import { cn, label, preview, when } from "@/lib/utils";

const download = (pid: string, id: string, name: string) =>
  downloadFile(`/projects/${pid}/documents/${encodeURIComponent(id)}?download=true`, name);

const DOC_LABEL: Record<string, string> = {
  summary: "Executive summary",
  report: "Detailed research report",
  dossier: "Technical dossier",
  programme_summary: "Programme summary",
};
const DOC_ORDER = ["programme_summary", "summary", "report", "dossier"];

export const docLabel = (type: string) => DOC_LABEL[type] ?? label(type);

type Execution = { key: string; number: number | null; date: string | null; adopted: boolean; runKind: string | null; runId: string | null; docs: DocumentOut[] };
type Group = { key: string; title: string; question: string | null; investigationId: string | null; latest: string | null; summaries: DocumentOut[]; executions: Execution[] };

/** Documents grouped by investigation, then execution (newest first); planning runs and
 * earlier-controller records are grouped on their own. */
export function groupDocuments(rows: DocumentOut[]): Group[] {
  const groups = new Map<string, Group>();
  for (const d of rows) {
    const historical = d.type.startsWith("historical_");
    const key = d.investigation_id ?? (historical ? "historical" : "other");
    let g = groups.get(key);
    if (!g) {
      g = {
        key,
        title: d.investigation_id ? d.investigation_title || d.title : historical ? "Earlier controller records" : "Other documents",
        question: d.investigation_id ? d.title : null,
        investigationId: d.investigation_id ?? null,
        latest: null,
        summaries: [],
        executions: [],
      };
      groups.set(key, g);
    }
    if (d.date && (!g.latest || d.date > g.latest)) g.latest = d.date;
    if (d.type === "programme_summary") {
      g.summaries.push(d);
      if (d.investigation_title) g.title = d.investigation_title;
      g.question = d.title;
      continue;
    }
    const ekey = d.run_id ?? d.id;
    let e = g.executions.find((x) => x.key === ekey);
    if (!e) {
      e = { key: ekey, number: d.execution ?? null, date: d.date ?? null, adopted: !!d.adopted, runKind: d.run_kind ?? null, runId: d.run_id, docs: [] };
      g.executions.push(e);
    }
    e.docs.push(d);
  }
  const rank = (t: string) => (DOC_ORDER.includes(t) ? DOC_ORDER.indexOf(t) : DOC_ORDER.length);
  const out = Array.from(groups.values());
  for (const g of out) {
    g.executions.sort((a, b) => (b.number ?? 0) - (a.number ?? 0) || (b.date ?? "").localeCompare(a.date ?? ""));
    g.executions.forEach((e) => e.docs.sort((a, b) => rank(a.type) - rank(b.type)));
  }
  const tail = (g: Group) => (g.investigationId ? 0 : g.key === "other" ? 1 : 2);
  return out.sort((a, b) => tail(a) - tail(b) || (b.latest ?? "").localeCompare(a.latest ?? ""));
}

export function DocumentsTab({ pid }: { pid: string }) {
  const docs = useDocuments(pid);
  const [params, setParams] = useSearchParams();
  const linked = params.get("doc");
  const [last, setLast] = useViewState<string>("selected", "");
  const [type, setType] = useViewState<string>("type", "");
  const [text, setText] = useViewState<string>("search", "");
  const compact = window.matchMedia?.("(max-width: 1023px)").matches ?? false;
  const [hidden, setHidden] = useViewState<boolean>("hide-library", compact);
  const library = React.useRef<HTMLDivElement>(null);
  React.useEffect(() => {
    if (!linked || linked === last || !docs.data) return;
    setLast(linked);
    if (compact) setHidden(true);
    if (library.current && library.current.getBoundingClientRect().top < 0) {
      library.current.scrollIntoView({ block: "start" });
    }
  }, [linked, last, compact, docs.data, setLast, setHidden]);
  return (
    <Query q={docs}>
      {(rows) => {
        if (!rows.length)
          return <Empty title="No documents">Reports, summaries and dossiers appear here when runs produce them.</Empty>;
        const selected = linked || (rows.some((d) => d.id === last) ? last : null);
        const visible = !selected || !hidden;
        const types = Array.from(new Set(rows.map((d) => d.type)));
        const needle = text.toLowerCase();
        const shown = rows.filter(
          (d) =>
            (!type || d.type === type) &&
            (!needle || [d.title, d.investigation_title ?? "", docLabel(d.type)].some((v) => v.toLowerCase().includes(needle))),
        );
        const groups = groupDocuments(shown);
        return (
          <div ref={library} className={cn("grid scroll-mt-14 items-start gap-6 lg:scroll-mt-4", visible && "lg:grid-cols-[minmax(18rem,1fr)_minmax(0,2fr)]")}>
            {selected && (
              <button type="button" aria-expanded={visible} onClick={() => setHidden(visible)}
                className="col-span-full inline-flex w-fit items-center gap-2 text-sm font-medium text-primary hover:underline">
                <PanelLeft className="size-4" /> {visible ? "Hide documents" : "Show documents"}
              </button>
            )}
            {visible && <Card className={cn("flex flex-col overflow-hidden lg:sticky lg:top-5 lg:max-h-[calc(100dvh-3rem)]", selected && "max-h-[max(20rem,45vh)]")}>
              <div className="flex flex-wrap gap-2 p-4">
                <div className="relative min-w-32 flex-1">
                  <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
                  <Input aria-label="Search documents" placeholder="Search documents" value={text} onChange={(e) => setText(e.target.value)} className="pl-8" />
                </div>
                <Select value={type} onChange={(e) => setType(e.target.value)} className="w-full min-w-0" aria-label="Document type">
                  <option value="">All types</option>
                  {types.map((t) => (
                    <option key={t} value={t}>
                      {docLabel(t)}
                    </option>
                  ))}
                </Select>
              </div>
              {selected && !shown.some((d) => d.id === selected) && rows.some((d) => d.id === selected) && (
                <p className="px-4 pb-2 text-sm text-muted-foreground">
                  The open document is filtered out.{" "}
                  <button type="button" className="text-primary hover:underline" onClick={() => { setType(""); setText(""); }}>Clear filters</button>
                </p>
              )}
              <div className="min-h-28 flex-1 overflow-y-auto px-2 pb-3">
                {groups.length ? (
                  groups.map((g, i) => (
                    <DocumentGroup
                      key={g.key}
                      group={g}
                      selected={selected}
                      initiallyOpen={i === 0}
                      reveal={linked !== null && linked !== last}
                      filtered={!!needle || !!type}
                      onSelect={(id) => {
                        if (compact) setHidden(true);
                        setParams({ doc: id });
                      }}
                    />
                  ))
                ) : (
                  <p className="p-3 text-sm text-muted-foreground">No document matches.</p>
                )}
              </div>
            </Card>}
            <DocumentViewer key={selected} pid={pid} id={selected} />
          </div>
        );
      }}
    </Query>
  );
}

// A filtered tree can be explored without disturbing the unfiltered tree.
function useFolder(id: string, initial: boolean, filtered: boolean, reveal: boolean) {
  const [open, setOpen] = useViewState<boolean>(`${filtered ? "matches" : "folder"}:${id}`, filtered || initial);
  React.useEffect(() => {
    if (reveal) setOpen(true);
  }, [reveal, setOpen]);
  return [open, setOpen] as const;
}

type TreeProps = {
  selected: string | null;
  filtered: boolean;
  initiallyOpen: boolean;
  reveal: boolean;
  onSelect: (id: string) => void;
};

function DocumentGroup({ group, selected, initiallyOpen, filtered, reveal, onSelect }: TreeProps & { group: Group }) {
  const holds = (docs: DocumentOut[]) => docs.some((d) => d.id === selected);
  const containsSelected = holds(group.summaries) || group.executions.some((e) => holds(e.docs));
  const [open, setOpen] = useFolder(group.key, initiallyOpen || containsSelected, filtered, reveal && containsSelected);
  const Icon = open ? FolderOpen : Folder;
  return (
    <div className="py-1">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="flex w-full items-start gap-2 rounded-md px-2 py-2 text-left hover:bg-muted/50"
        title={group.question ?? undefined}
      >
        <Icon className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1">
          <span className="text-base font-medium wrap-anywhere">{preview(group.title, 65)}</span>
        </span>
      </button>
      {open ? (
        <div className="flex flex-col gap-2 pb-1 pl-5">
          {group.summaries.map((d) => (
            <DocumentRow key={d.id} doc={d} selected={selected === d.id} onSelect={onSelect} />
          ))}
          {group.executions.map((e, i) => (
            <ExecutionDocs key={e.key} execution={e} grouped={!!group.investigationId} initiallyOpen={i === 0 || holds(e.docs)}
              filtered={filtered} reveal={reveal && holds(e.docs)} selected={selected} onSelect={onSelect} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ExecutionDocs({ execution: e, grouped, initiallyOpen, filtered, reveal, selected, onSelect }: TreeProps & { execution: Execution; grouped: boolean }) {
  const [open, setOpen] = useFolder(e.key, initiallyOpen, filtered, reveal);
  if (!grouped) return <>{e.docs.map((d) => <DocumentRow key={d.id} doc={d} selected={selected === d.id} onSelect={onSelect} showTitle />)}</>;
  return (
    <div>
      <Toggle open={open} onChange={setOpen} className="flex w-full flex-wrap gap-1.5 text-muted-foreground hover:text-foreground">
        <span>{day(e.date)} · Execution {e.number ?? "?"}</span>
        {e.adopted && <span>· adopted</span>}
        {e.runKind === "child" && <span>· child</span>}
      </Toggle>
      {open ? (
        <div className="flex flex-col pl-4">
          {e.docs.map((d) => (
            <DocumentRow key={d.id} doc={d} selected={selected === d.id} onSelect={onSelect} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function DocumentRow({ doc: d, selected, onSelect, showTitle }: { doc: DocumentOut; selected: boolean; onSelect: (id: string) => void; showTitle?: boolean }) {
  const Icon = d.type === "dossier" ? FileCode2 : FileText;
  return (
    <button
      type="button"
      aria-current={selected ? "true" : undefined}
      onClick={() => onSelect(d.id)}
      className={cn("flex w-full flex-wrap items-center gap-2 rounded-md px-2 py-2 text-left text-sm hover:bg-muted/50", selected && "bg-accent", !d.available && "opacity-60")}
    >
      <Icon className="size-3.5 shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 wrap-anywhere">{showTitle ? d.title : docLabel(d.type)}</span>
      {showTitle && d.report_state && d.report_state !== "narrative" ? <ReportBadge value={d.report_state} /> : null}
      {!d.available ? <Badge tone="amber">file missing</Badge> : null}
    </button>
  );
}

const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) : "undated");

function DocumentViewer({ pid, id }: { pid: string; id: string | null }) {
  const doc = useDocument(pid, id);
  const [error, setError] = React.useState<string | null>(null);
  if (!id)
    return (
      <Card className="flex items-center justify-center p-10">
        <Empty title="Select a document" icon={<FileText className="size-6" />} />
      </Card>
    );
  if (doc.isLoading) return <Loading rows={8} />;
  if (doc.error) return <ErrorState error={doc.error} />;
  const d = doc.data!;
  return (
    <Card className="mx-auto w-full max-w-[90ch] px-5 py-6 sm:px-8 sm:py-8">
      <div className="mx-auto mb-8 flex max-w-[75ch] flex-wrap items-start justify-between gap-4">
        <div className="min-w-0 flex-[1_1_16rem] wrap-anywhere">
          <h2 className="text-xl font-semibold">{preview(d.investigation_title || d.title)}</h2>
          <div className="mt-1 text-sm text-muted-foreground">
            {docLabel(d.type)}{d.execution ? ` · Execution ${d.execution}` : ""}
            {d.adopted && " · adopted"}
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-4">
          <Dialog>
            <DialogTrigger className="text-sm font-medium text-primary hover:underline">Details</DialogTrigger>
            <SheetContent>
              <DialogHeader title="Document details" />
              {d.investigation_title && <h3 className="text-lg font-medium">{d.investigation_title}</h3>}
              <p>{d.title}</p>
              <KV items={[
                ["Document", docLabel(d.type)],
                ["Date", when(d.date)],
                ["Execution", d.execution],
                ["Adopted", d.adopted ? "Yes" : "No"],
                ["Report", label(d.report_state)],
                ["Run type", label(d.run_kind)],
                ["Run", d.run_id && <Link to={`/runs/${d.run_id}`} className="text-primary hover:underline">{d.run_id}</Link>],
              ]} />
            </SheetContent>
          </Dialog>
          <Button
            size="sm"
            variant="outline"
            onClick={() => download(pid, d.id, `${d.run_id ?? d.type}.md`).catch((e: Error) => setError(e.message))}
          >
            <Download /> Markdown
          </Button>
        </div>
      </div>
      {d.note ? (
        <Alert tone="info" className="mx-auto mb-5 max-w-[75ch]">
          {d.note}
        </Alert>
      ) : null}
      {d.report_state && d.report_state !== "narrative" ? (
        <Alert tone="warning" className="mx-auto mb-5 max-w-[75ch]">
          Report state: {label(d.report_state)}. Read it with the investigation's coverage and gaps in mind.
        </Alert>
      ) : null}
      {error ? (
        <Alert tone="error" className="mx-auto mb-5 max-w-[75ch]">
          {error}
        </Alert>
      ) : null}
      <article className="min-w-0">
        {d.markdown ? <Markdown>{d.markdown}</Markdown> : <Unavailable text="empty document" />}
      </article>
    </Card>
  );
}
