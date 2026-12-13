import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  type Conflicts,
  type Consolidation,
  type DocumentOut,
  type DocumentText,
  type EvidenceDetail,
  type Findings,
  type GapWithInvestigation,
  type InvestigationDetail,
  type InvestigationSummary,
  type JobOut,
  type ModelProfile,
  type Overview,
  type PlanDetail,
  type PlanSummary,
  type ProjectConfiguration,
  type ProjectSummary,
  type ProjectMetrics,
  type Resources,
  type Reviews,
  type RunDetail,
  type RunSummary,
  type Sources,
  type System,
} from "./client";

/** Live views poll while something is executing; settled views stay quiet. */
export const LIVE = 2500;
const ACTIVE_RUN = new Set(["running", "waiting_on_child"]);
const ACTIVE_JOB = new Set(["queued", "running"]);

export const useProjects = () =>
  useQuery({
    queryKey: ["projects"],
    queryFn: () => api.get<ProjectSummary[]>("/projects"),
    refetchInterval: (q) => (q.state.data?.some((p) => p.active_runs || p.active_jobs) ? LIVE : 15000),
  });

export const useOverview = (pid: string) =>
  useQuery({
    queryKey: ["overview", pid],
    queryFn: () => api.get<Overview>(`/projects/${pid}`),
    refetchInterval: (q) =>
      q.state.data?.recent_runs.some((r) => ACTIVE_RUN.has(r.state) || (r.job && ACTIVE_JOB.has(r.job.status)))
        ? LIVE
        : 10000,
  });

export const useProjectMetrics = (pid: string, active = false) =>
  useQuery({
    queryKey: ["metrics", pid],
    queryFn: () => api.get<ProjectMetrics>(`/projects/${pid}/metrics`),
    refetchInterval: active ? 5000 : 30000,
  });

export const useInvestigations = (pid: string) =>
  useQuery({
    queryKey: ["investigations", pid],
    queryFn: () => api.get<InvestigationSummary[]>(`/projects/${pid}/investigations`),
    refetchInterval: (q) => (q.state.data?.some((i) => i.lifecycle === "running") ? LIVE : 10000),
  });

export const useInvestigation = (tid: string) =>
  useQuery({
    queryKey: ["investigation", tid],
    queryFn: () => api.get<InvestigationDetail>(`/investigations/${tid}`),
    refetchInterval: (q) => (q.state.data?.lifecycle === "running" ? LIVE : false),
  });

export const useFindings = (
  pid: string,
  params: { q?: string; verification?: string; offset: number; limit: number },
) => {
  const search = new URLSearchParams({ offset: String(params.offset), limit: String(params.limit) });
  if (params.q) search.set("q", params.q);
  if (params.verification) search.set("verification", params.verification);
  return useQuery({
    queryKey: ["findings", pid, params],
    queryFn: () => api.get<Findings>(`/projects/${pid}/findings?${search}`),
    placeholderData: keepPreviousData,
  });
};

export const useEvidence = (eid: string | null) =>
  useQuery({
    queryKey: ["evidence", eid],
    queryFn: () => api.get<EvidenceDetail>(`/evidence/${eid}`),
    enabled: !!eid,
  });

export const useSources = (pid: string, params: { q?: string; offset: number; limit: number }) => {
  const search = new URLSearchParams({ offset: String(params.offset), limit: String(params.limit) });
  if (params.q) search.set("q", params.q);
  return useQuery({
    queryKey: ["sources", pid, params],
    queryFn: () => api.get<Sources>(`/projects/${pid}/sources?${search}`),
    placeholderData: keepPreviousData,
  });
};

export const useGaps = (pid: string) =>
  useQuery({ queryKey: ["gaps", pid], queryFn: () => api.get<GapWithInvestigation[]>(`/projects/${pid}/gaps?include_closed=true`) });

export const useConflicts = (pid: string) =>
  useQuery({ queryKey: ["conflicts", pid], queryFn: () => api.get<Conflicts>(`/projects/${pid}/conflicts`) });

export const useConsolidation = (pid: string) =>
  useQuery({
    queryKey: ["consolidation", pid],
    queryFn: () => api.get<Consolidation>(`/projects/${pid}/consolidation`),
  });

export const useDocuments = (pid: string) =>
  useQuery({ queryKey: ["documents", pid], queryFn: () => api.get<DocumentOut[]>(`/projects/${pid}/documents`) });

export const useDocument = (pid: string, docId: string | null) =>
  useQuery({
    queryKey: ["document", pid, docId],
    queryFn: () => api.get<DocumentText>(`/projects/${pid}/documents/${encodeURIComponent(docId ?? "")}`),
    enabled: !!docId,
  });

export const useProjectRuns = (pid: string) =>
  useQuery({
    queryKey: ["runs", pid],
    queryFn: () => api.get<RunSummary[]>(`/projects/${pid}/runs`),
    refetchInterval: (q) => (q.state.data?.some((r) => ACTIVE_RUN.has(r.state)) ? LIVE : 10000),
  });

export const useActiveRuns = () =>
  useQuery({ queryKey: ["runs", "active"], queryFn: () => api.get<RunSummary[]>("/runs?active=true"), refetchInterval: LIVE });

export const useAllRuns = () =>
  useQuery({ queryKey: ["runs", "all"], queryFn: () => api.get<RunSummary[]>("/runs?limit=200"), refetchInterval: 10000 });

export const useRun = (rid: string) =>
  useQuery({
    queryKey: ["run", rid],
    queryFn: () => api.get<RunDetail>(`/runs/${rid}`),
    refetchInterval: (q) => {
      const d = q.state.data;
      if (!d) return false;
      return ACTIVE_RUN.has(d.state) || d.jobs.some((j) => ACTIVE_JOB.has(j.status)) ? LIVE : false;
    },
  });

export const useJobs = (pid?: string) =>
  useQuery({
    queryKey: ["jobs", pid ?? "all"],
    queryFn: () => api.get<JobOut[]>(pid ? `/jobs?project_id=${pid}` : "/jobs"),
    refetchInterval: (q) => (q.state.data?.some((j) => ACTIVE_JOB.has(j.status)) ? LIVE : 8000),
  });

export const useResources = (pid: string) =>
  useQuery({ queryKey: ["resources", pid], queryFn: () => api.get<Resources>(`/projects/${pid}/resources`) });

export const useConfiguration = (pid: string) =>
  useQuery({
    queryKey: ["configuration", pid],
    queryFn: () => api.get<ProjectConfiguration>(`/projects/${pid}/configuration`),
  });

export const useReviews = (pid?: string) =>
  useQuery({
    queryKey: ["reviews", pid ?? "all"],
    queryFn: () => api.get<Reviews>(pid ? `/reviews?project_id=${pid}` : "/reviews"),
    refetchInterval: 10000,
  });

export const useSystem = () =>
  useQuery({ queryKey: ["system"], queryFn: () => api.get<System>("/system"), refetchInterval: 10000 });

export const useModels = () =>
  useQuery({ queryKey: ["models"], queryFn: () => api.get<ModelProfile[]>("/models"), staleTime: 60000 });

export const usePlans = (pid: string) =>
  useQuery({ queryKey: ["plans", pid], queryFn: () => api.get<PlanSummary[]>(`/projects/${pid}/plans`) });

export const usePlan = (planId: string) =>
  useQuery({
    queryKey: ["plan", planId],
    queryFn: () => api.get<PlanDetail>(`/plans/${planId}`),
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => ACTIVE_JOB.has(j.status)) ? LIVE : false),
  });

/** A command: after it settles, every view refreshes from the server (no optimistic state). */
export function useCommand<TBody, TResult>(fn: (body: TBody) => Promise<TResult>) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSettled: () => client.invalidateQueries(),
  });
}
