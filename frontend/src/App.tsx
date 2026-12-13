import * as React from "react";
import { Link, NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { Activity, FlaskConical, FolderKanban, Inbox, KeyRound, Menu, Server } from "lucide-react";
import { ApiError, setToken } from "@/api/client";
import { useActiveRuns, useJobs, useProjects, useReviews, useSystem } from "@/api/hooks";
import { Alert, Button, Field, Input } from "@/components/ui";
import { cn } from "@/lib/utils";
import { ProjectsPage, NewProjectPage } from "@/pages/projects";
import { ProjectLayout } from "@/pages/project";
import { InvestigationPage } from "@/pages/investigation";
import { RunPage, ActivityPage } from "@/pages/runs";
import { EvidencePage } from "@/pages/knowledge";
import { PlanPage } from "@/pages/plan";
import { ReviewsPage } from "@/pages/reviews";
import { SystemPage } from "@/pages/system";

function NavItem({ to, icon, children, count }: { to: string; icon: React.ReactNode; children: React.ReactNode; count?: number }) {
  return (
    <NavLink
      to={to}
      end={to === "/"}
      className={({ isActive }) =>
        cn(
          "flex items-center gap-2 rounded-md px-2.5 py-1.5 text-sm text-muted-foreground hover:bg-accent hover:text-accent-foreground",
          isActive && "bg-accent font-medium text-accent-foreground",
        )
      }
    >
      <span className="[&_svg]:size-4">{icon}</span>
      <span className="flex-1">{children}</span>
      {count ? (
        <span className="rounded-full bg-primary px-1.5 text-[10px] font-semibold leading-4 text-primary-foreground tabular-nums">{count}</span>
      ) : null}
    </NavLink>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const projects = useProjects();
  const active = useActiveRuns();
  const jobs = useJobs();
  const reviews = useReviews();
  const running = (active.data?.length ?? 0) + (jobs.data?.filter((j) => j.status === "queued").length ?? 0);
  return (
    <aside className="flex h-full w-60 shrink-0 flex-col gap-4 border-r bg-sidebar p-3" onClick={onNavigate}>
      <Link to="/" className="flex items-center gap-2 px-2 pt-1">
        <div className="flex size-7 items-center justify-center rounded-md bg-primary text-primary-foreground">
          <FlaskConical className="size-4" />
        </div>
        <div className="leading-tight">
          <div className="text-sm font-semibold">Research</div>
          <div className="text-[11px] text-muted-foreground">Management dashboard</div>
        </div>
      </Link>
      <nav className="flex flex-col gap-0.5">
        <NavItem to="/" icon={<FolderKanban />}>
          Projects
        </NavItem>
        <NavItem to="/activity" icon={<Activity />} count={running}>
          Active work
        </NavItem>
        <NavItem to="/reviews" icon={<Inbox />} count={reviews.data?.items.length}>
          Review inbox
        </NavItem>
        <NavItem to="/system" icon={<Server />}>
          System
        </NavItem>
      </nav>
      <div className="flex min-h-0 flex-1 flex-col gap-1">
        <div className="px-2.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Projects</div>
        <div className="flex min-h-0 flex-col gap-0.5 overflow-y-auto">
          {projects.data
            ?.filter((p) => p.status !== "archived")
            .map((p) => (
              <NavLink
                key={p.id}
                to={`/projects/${p.id}`}
                title={p.name}
                className={({ isActive }) =>
                  cn(
                    "flex items-center gap-2 truncate rounded-md px-2.5 py-1 text-[13px] text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                    isActive && "bg-accent text-accent-foreground",
                  )
                }
              >
                <span className={cn("size-1.5 shrink-0 rounded-full", p.active_runs || p.active_jobs ? "bg-violet-500 animate-pulse" : "bg-border")} />
                <span className="truncate">{p.name}</span>
              </NavLink>
            ))}
        </div>
      </div>
      <SystemStrip />
    </aside>
  );
}

function SystemStrip() {
  const system = useSystem();
  if (!system.data) return null;
  const s = system.data;
  const mismatch = s.revision !== s.expected_revision && s.expected_revision;
  return (
    <div className="rounded-md border bg-card px-2.5 py-2 text-[11px] text-muted-foreground">
      <div className="truncate" title={s.database}>
        DB {s.database}
      </div>
      <div className={cn(mismatch && "text-amber-600 font-medium")}>
        schema {s.revision?.slice(0, 7) ?? "?"}
        {mismatch ? " (migration pending)" : ""}
      </div>
    </div>
  );
}

function TokenGate({ children }: { children: React.ReactNode }) {
  const system = useSystem();
  const [value, setValue] = React.useState("");
  if (system.error instanceof ApiError && system.error.status === 401) {
    return (
      <div className="mx-auto mt-24 flex max-w-sm flex-col gap-4 rounded-lg border bg-card p-6">
        <div className="flex items-center gap-2 font-semibold">
          <KeyRound className="size-4" /> API token required
        </div>
        <p className="text-sm text-muted-foreground">This dashboard is protected by ARE_API_TOKEN. The token is kept only for this browser tab.</p>
        <Field label="Token">
          <Input type="password" value={value} onChange={(e) => setValue(e.target.value)} autoComplete="off" />
        </Field>
        <Button
          onClick={() => {
            setToken(value);
            window.location.reload();
          }}
          disabled={!value}
        >
          Continue
        </Button>
      </div>
    );
  }
  if (system.error && !(system.error instanceof ApiError)) {
    return (
      <div className="mx-auto mt-24 max-w-md">
        <Alert tone="error" title="The API is not reachable">
          Start it with <code>research-engine serve</code> (or <code>docker compose up api</code>), then reload.
        </Alert>
      </div>
    );
  }
  return <>{children}</>;
}

export function App() {
  const [open, setOpen] = React.useState(false);
  const location = useLocation();
  React.useEffect(() => setOpen(false), [location.pathname]);
  return (
    <TokenGate>
      <div className="flex h-full">
        <div className="hidden lg:block">
          <Sidebar />
        </div>
        {open ? (
          <div className="fixed inset-0 z-40 flex lg:hidden">
            <Sidebar />
            <button className="flex-1 bg-black/30" aria-label="Close menu" onClick={() => setOpen(false)} />
          </div>
        ) : null}
        <main className="min-w-0 flex-1 overflow-y-auto">
          <div className="sticky top-0 z-30 flex items-center gap-2 border-b bg-background/90 px-4 py-2 backdrop-blur lg:hidden">
            <Button variant="ghost" size="icon" aria-label="Open menu" onClick={() => setOpen(true)}>
              <Menu />
            </Button>
            <span className="text-sm font-semibold">Research</span>
          </div>
          <div className="mx-auto max-w-[1400px] px-4 py-6 lg:px-8">
            <Routes>
              <Route path="/" element={<ProjectsPage />} />
              <Route path="/projects/new" element={<NewProjectPage />} />
              <Route path="/projects/:pid/investigations/:tid" element={<InvestigationPage />} />
              <Route path="/projects/:pid/plans/:planId" element={<PlanPage />} />
              <Route path="/projects/:pid/*" element={<ProjectLayout />} />
              <Route path="/runs/:rid" element={<RunPage />} />
              <Route path="/evidence/:eid" element={<EvidencePage />} />
              <Route path="/activity" element={<ActivityPage />} />
              <Route path="/reviews" element={<ReviewsPage />} />
              <Route path="/system" element={<SystemPage />} />
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </div>
        </main>
      </div>
    </TokenGate>
  );
}
