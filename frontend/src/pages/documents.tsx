import * as React from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Download, FileText, Search } from "lucide-react";
import { downloadFile } from "@/api/client";
import { useDocument, useDocuments } from "@/api/hooks";
import { Empty, ErrorState, Loading, Markdown, Query, ReportBadge, Unavailable } from "@/components/common";
import { Alert, Badge, Button, Card, Input, Select } from "@/components/ui";
import { cn, label, when } from "@/lib/utils";

const download = (pid: string, id: string, name: string) =>
  downloadFile(`/projects/${pid}/documents/${encodeURIComponent(id)}?download=true`, name);

export function DocumentsTab({ pid }: { pid: string }) {
  const docs = useDocuments(pid);
  const [params, setParams] = useSearchParams();
  const selected = params.get("doc");
  const [type, setType] = React.useState("");
  const [text, setText] = React.useState("");
  return (
    <Query q={docs}>
      {(rows) => {
        const types = Array.from(new Set(rows.map((d) => d.type)));
        const shown = rows.filter(
          (d) => (!type || d.type === type) && (!text || d.title.toLowerCase().includes(text.toLowerCase())),
        );
        if (!rows.length)
          return <Empty title="No documents">Reports, summaries and dossiers appear here when runs produce them.</Empty>;
        return (
          <div className="grid gap-5 lg:grid-cols-[minmax(280px,1fr)_2fr]">
            <Card className="flex max-h-[calc(100vh-14rem)] flex-col overflow-hidden">
              <div className="flex gap-2 border-b p-3">
                <div className="relative flex-1">
                  <Search className="absolute left-2 top-2.5 size-4 text-muted-foreground" />
                  <Input placeholder="Filter" value={text} onChange={(e) => setText(e.target.value)} className="h-8 pl-7 text-xs" />
                </div>
                <Select value={type} onChange={(e) => setType(e.target.value)} className="h-8 text-xs" aria-label="Document type">
                  <option value="">All types</option>
                  {types.map((t) => (
                    <option key={t} value={t}>
                      {label(t)}
                    </option>
                  ))}
                </Select>
              </div>
              <div className="flex-1 overflow-y-auto">
                {shown.map((d) => (
                  <button
                    key={d.id}
                    onClick={() => setParams({ doc: d.id })}
                    className={cn(
                      "flex w-full flex-col gap-1 border-b px-3 py-2.5 text-left hover:bg-muted/50",
                      selected === d.id && "bg-accent",
                      !d.available && "opacity-60",
                    )}
                  >
                    <span className="line-clamp-2 text-sm">{d.title}</span>
                    <span className="flex flex-wrap items-center gap-1">
                      <Badge tone="outline">{label(d.type)}</Badge>
                      <ReportBadge value={d.report_state} />
                      {!d.available ? <Badge tone="amber">file missing</Badge> : null}
                      <span className="text-[11px] text-muted-foreground">{when(d.date)}</span>
                    </span>
                  </button>
                ))}
              </div>
            </Card>
            <DocumentViewer pid={pid} id={selected} />
          </div>
        );
      }}
    </Query>
  );
}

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
    <Card className="flex min-w-0 flex-col">
      <div className="flex flex-wrap items-start justify-between gap-2 border-b p-4">
        <div className="min-w-0 flex-1">
          <h2 className="line-clamp-2 font-semibold">{d.title}</h2>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
            <Badge tone="outline">{label(d.type)}</Badge>
            <ReportBadge value={d.report_state} />
            <span>{when(d.date)}</span>
            {d.run_id ? (
              <Link to={`/runs/${d.run_id}`} className="text-primary hover:underline">
                run {d.run_id.slice(0, 8)}
              </Link>
            ) : null}
          </div>
        </div>
        <Button
          size="sm"
          variant="outline"
          onClick={() =>
            download(pid, d.id, `${d.run_id ?? d.type}.md`).catch((e: Error) => setError(e.message))
          }
        >
          <Download /> Markdown
        </Button>
      </div>
      {d.note ? (
        <Alert tone="info" className="m-4 mb-0">
          {d.note}
        </Alert>
      ) : null}
      {d.report_state && d.report_state !== "narrative" ? (
        <Alert tone="warning" className="m-4 mb-0">
          Report state: {label(d.report_state)}. Read it with the investigation's coverage and gaps in mind.
        </Alert>
      ) : null}
      {error ? (
        <Alert tone="error" className="m-4 mb-0">
          {error}
        </Alert>
      ) : null}
      <div className="max-h-[calc(100vh-16rem)] overflow-y-auto p-5">
        {d.markdown ? <Markdown>{d.markdown}</Markdown> : <Unavailable text="empty document" />}
      </div>
    </Card>
  );
}
