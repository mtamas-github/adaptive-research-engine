import * as React from "react";
import { Link, useNavigate } from "react-router-dom";
import { Archive, Plus } from "lucide-react";
import { api, type ProjectSummary, type Workspace } from "@/api/client";
import { useCommand, useModels, useProjects } from "@/api/hooks";
import { Distribution } from "@/components/charts";
import { Empty, errorText, Money, PageHeader, Query, useNotify } from "@/components/common";
import { Alert, Badge, Button, Card, Field, Input, Select, Textarea } from "@/components/ui";
import { useViewState } from "@/components/reading";
import { ago } from "@/lib/utils";

export function ProjectsPage() {
  const projects = useProjects();
  const [archived, setArchived] = useViewState<boolean>("archived", false);
  return (
    <>
      <PageHeader
        title="Research projects"
        description="Each project holds an objective, its investigations, collected evidence and recorded resource use."
        actions={
          <>
            <Button variant="outline" size="sm" onClick={() => setArchived(!archived)}>
              <Archive /> {archived ? "Hide archived" : "Show archived"}
            </Button>
            <Button asChild>
              <Link to="/projects/new">
                <Plus /> New project
              </Link>
            </Button>
          </>
        }
      />
      <Query q={projects}>
        {(rows) => {
          const shown = rows.filter((p) => archived || p.status !== "archived");
          if (!shown.length)
            return (
              <Empty title="No projects yet">
                Create a project to record an objective and plan bounded investigations. Existing CLI projects appear here automatically.
              </Empty>
            );
          return (
            <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
              {shown.map((p) => (
                <ProjectCard key={p.id} p={p} />
              ))}
            </div>
          );
        }}
      </Query>
    </>
  );
}

function ProjectCard({ p }: { p: ProjectSummary }) {
  return (
    <Link to={`/projects/${p.id}`} className="group">
      <Card className="flex h-full flex-col gap-3 p-4 transition-shadow group-hover:shadow-md">
        <div className="flex items-start justify-between gap-2">
          <h3 className="line-clamp-2 text-lg font-semibold leading-snug">{p.name}</h3>
          {p.status === "archived" ? <Badge>archived</Badge> : null}
        </div>
        <p className="line-clamp-3 text-base text-muted-foreground">{p.objective || "No objective recorded."}</p>
        <div className="mt-auto space-y-2">
          <div className="text-sm font-medium">Investigation coverage</div>
          <Distribution name="Investigations" counts={p.coverage} />
        </div>
        <div className="flex flex-wrap gap-1.5 empty:hidden">
          {p.active_runs ? <Badge tone="violet">{p.active_runs} running</Badge> : null}
          {p.active_jobs ? <Badge tone="blue">{p.active_jobs} queued</Badge> : null}
          {p.pending_reviews ? <Badge tone="amber">{p.pending_reviews} to review</Badge> : null}
        </div>
        <div className="flex items-center justify-between border-t pt-2 text-sm text-muted-foreground">
          <span>
            {p.investigations} investigation{p.investigations === 1 ? "" : "s"} · last activity {ago(p.last_activity)}
          </span>
          <span title="Recorded provider expenditure">
            <Money value={p.recorded_usd} />
          </span>
        </div>
      </Card>
    </Link>
  );
}

export const EMPTY_WORKSPACE: Workspace = {
  objective: "",
  background: "",
  scope: { jurisdiction: null, languages: ["en"], exclusions: [], reference_date: null },
  constraints: "",
  envelope_usd: null,
  profile: null,
  sources: {
    use_acquisition_permissions: true,
    open_web_default: false,
    permissions_file: null,
    permitted_hosts: [],
    denied_hosts: [],
  },
  default_limits: { max_usd: "1", max_active_seconds: 1800, max_rounds: 3 },
};

export const lines = (v: string) =>
  v
    .split(/\n|,/)
    .map((s) => s.trim())
    .filter(Boolean);

/** The project workspace: defaults for future plans and executions only. */
export function WorkspaceForm({ value, onChange }: { value: Workspace; onChange: (w: Workspace) => void }) {
  const models = useModels();
  const set = (patch: Partial<Workspace>) => onChange({ ...value, ...patch });
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <Field label="Research objective" className="md:col-span-2" hint="What the project is trying to understand. Factual; no outcome is assumed.">
        <Textarea rows={3} value={value.objective} onChange={(e) => set({ objective: e.target.value })} />
      </Field>
      <Field label="Background" className="md:col-span-2" hint="Context a planner and investigators may rely on.">
        <Textarea rows={4} value={value.background} onChange={(e) => set({ background: e.target.value })} />
      </Field>
      <Field label="Constraints" className="md:col-span-2" hint="Exclusions, sensitivities and limits investigations must respect.">
        <Textarea rows={3} value={value.constraints} onChange={(e) => set({ constraints: e.target.value })} />
      </Field>
      <Field label="Jurisdiction">
        <Input value={value.scope.jurisdiction ?? ""} placeholder="e.g. US" onChange={(e) => set({ scope: { ...value.scope, jurisdiction: e.target.value || null } })} />
      </Field>
      <Field label="Languages" hint="Comma separated ISO codes.">
        <Input
          value={(value.scope.languages ?? []).join(", ")}
          onChange={(e) => set({ scope: { ...value.scope, languages: lines(e.target.value) } })}
        />
      </Field>
      <Field label="Reference date" hint="Facts are assessed as of this date (optional).">
        <Input type="date" value={value.scope.reference_date ?? ""} onChange={(e) => set({ scope: { ...value.scope, reference_date: e.target.value || null } })} />
      </Field>
      <Field label="Overall budget envelope (USD)" hint="Planning guidance; never authorises spending.">
        <Input
          type="number"
          min="0"
          step="0.01"
          value={value.envelope_usd ?? ""}
          onChange={(e) => set({ envelope_usd: e.target.value || null })}
        />
      </Field>
      <Field label="Scope exclusions" className="md:col-span-2" hint="One per line.">
        <Textarea
          rows={2}
          value={(value.scope.exclusions ?? []).join("\n")}
          onChange={(e) => set({ scope: { ...value.scope, exclusions: lines(e.target.value) } })}
        />
      </Field>
      <Field label="Default per-investigation cap (USD)">
        <Input
          type="number"
          min="0.01"
          step="0.01"
          value={value.default_limits.max_usd}
          onChange={(e) => set({ default_limits: { ...value.default_limits, max_usd: e.target.value } })}
        />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Default rounds">
          <Input
            type="number"
            min="1"
            max="12"
            value={value.default_limits.max_rounds}
            onChange={(e) => set({ default_limits: { ...value.default_limits, max_rounds: Number(e.target.value) } })}
          />
        </Field>
        <Field label="Default active minutes">
          <Input
            type="number"
            min="1"
            value={Math.round((value.default_limits.max_active_seconds ?? 1800) / 60)}
            onChange={(e) => set({ default_limits: { ...value.default_limits, max_active_seconds: Number(e.target.value) * 60 } })}
          />
        </Field>
      </div>
      <Field label="Model profile for pre-planning" hint="Used only when you explicitly ask for AI pre-planning.">
        <Select value={value.profile ?? ""} onChange={(e) => set({ profile: e.target.value || null })}>
          <option value="">Configured default</option>
          {models.data?.map((m) => (
            <option key={m.name} value={m.name}>
              {m.name} ({m.model}){m.requires_approval ? " — needs approval" : ""}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="Source policy" hint="Acquisition permissions stay in the engine's configuration; these only narrow them.">
        <div className="flex flex-col gap-1.5 text-sm">
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={value.sources.use_acquisition_permissions}
              onChange={(e) => set({ sources: { ...value.sources, use_acquisition_permissions: e.target.checked } })}
            />
            Apply configured acquisition permissions
          </label>
        </div>
      </Field>
      <Field
        label="Reviewed permissions file"
        hint="Optional. A reviewed YAML file whose acquisition_permissions replace the installation's rules for this project's dashboard runs (as a brief's sources.permissions_file does). Absolute path on the machine running the worker."
      >
        <Input
          value={value.sources.permissions_file ?? ""}
          placeholder="/path/to/permissions.yaml"
          onChange={(e) => set({ sources: { ...value.sources, permissions_file: e.target.value.trim() || null } })}
        />
      </Field>
      <Field label="Permitted hosts (narrowing)" hint="If set, investigations may fetch only these hosts. One per line.">
        <Textarea
          rows={2}
          value={value.sources.permitted_hosts.join("\n")}
          onChange={(e) => set({ sources: { ...value.sources, permitted_hosts: lines(e.target.value) } })}
        />
      </Field>
      <Field label="Denied hosts" hint="Never fetched. One per line.">
        <Textarea
          rows={2}
          value={value.sources.denied_hosts.join("\n")}
          onChange={(e) => set({ sources: { ...value.sources, denied_hosts: lines(e.target.value) } })}
        />
      </Field>
    </div>
  );
}

export function NewProjectPage() {
  const navigate = useNavigate();
  const notify = useNotify();
  const [name, setName] = React.useState("");
  const [workspace, setWorkspace] = React.useState<Workspace>(EMPTY_WORKSPACE);
  const create = useCommand((body: { name: string; workspace: Workspace }) => api.post<ProjectSummary>("/projects", body));
  return (
    <>
      <PageHeader
        title="New research project"
        crumbs={[{ label: "Projects", to: "/" }, { label: "New" }]}
        description="A project records the objective and defaults. Nothing runs until you approve a plan and authorise an execution."
      />
      <Card className="flex max-w-4xl flex-col gap-5 p-5">
        <Field label="Project name">
          <Input value={name} onChange={(e) => setName(e.target.value)} autoFocus />
        </Field>
        <WorkspaceForm value={workspace} onChange={setWorkspace} />
        {create.error ? <Alert tone="error">{errorText(create.error)}</Alert> : null}
        <div className="flex justify-end gap-2">
          <Button variant="outline" asChild>
            <Link to="/">Cancel</Link>
          </Button>
          <Button
            disabled={!name.trim() || create.isPending}
            onClick={() =>
              create.mutate(
                { name: name.trim(), workspace },
                {
                  onSuccess: (p) => {
                    notify("success", "Project created");
                    navigate(`/projects/${p.id}`);
                  },
                },
              )
            }
          >
            Create project
          </Button>
        </div>
      </Card>
    </>
  );
}
