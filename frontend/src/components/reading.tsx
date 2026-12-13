import * as React from "react";
import { useLocation } from "react-router-dom";
import { ChevronRight } from "lucide-react";
import { cn, preview } from "@/lib/utils";

/** Only UI preferences live in this tab. Route paths isolate projects and views. */
export function useViewState<T extends string | number | boolean>(name: string, initial: T) {
  const { pathname } = useLocation();
  const key = `dashboard:${pathname}:${name}`;
  function read() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(key) ?? "null");
      if (typeof saved === typeof initial) return { key, value: saved as T };
    } catch { /* Storage may be disabled. */ }
    return { key, value: initial };
  }
  const [state, setState] = React.useState(read);
  if (state.key !== key) setState(read());
  const update = React.useCallback((value: T) => {
    setState({ key, value });
    try {
      sessionStorage.setItem(key, JSON.stringify(value));
    } catch { /* Keep the control usable without storage. */ }
  }, [key]);
  return [state.value, update] as const;
}

export function ExpandText({ id, text, limit = 200 }: { id: string; text: string; limit?: number }) {
  const [open, setOpen] = useViewState<boolean>(id, false);
  const snippet = preview(text, limit);
  return (
    <span className="wrap-anywhere">
      <span className={open ? "whitespace-pre-wrap" : undefined}>{open ? text : snippet}</span>
      {snippet !== text && (
        <button type="button" aria-expanded={open} onClick={() => setOpen(!open)} className="ml-1 text-sm font-medium text-primary hover:underline">
          {open ? "Show less" : "Read more"}
        </button>
      )}
    </span>
  );
}

export function Toggle({ open, onChange, children, className }: {
  open: boolean;
  onChange: (open: boolean) => void;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <button type="button" aria-expanded={open} onClick={() => onChange(!open)}
      className={cn("inline-flex items-center gap-1 py-1 text-left text-sm font-medium text-primary hover:underline", className)}>
      <ChevronRight className={cn("size-4 shrink-0", open && "rotate-90")} />
      {children}
    </button>
  );
}

export function Disclosure({ id, title, children }: { id: string; title: React.ReactNode; children: React.ReactNode }) {
  const [open, setOpen] = useViewState<boolean>(id, false);
  return (
    <div className="min-w-0 wrap-anywhere">
      <Toggle open={open} onChange={setOpen} className="w-full gap-2 py-2 text-base font-normal text-foreground">
        {title}
      </Toggle>
      {open && <div className="space-y-3 pb-4 pl-6 pt-1">{children}</div>}
    </div>
  );
}

export function Metric({ title, value }: { title: string; value: React.ReactNode }) {
  return (
    <div>
      <div className="text-sm text-muted-foreground">{title}</div>
      <div className="mt-1 text-xl font-semibold tabular-nums">{value}</div>
    </div>
  );
}
