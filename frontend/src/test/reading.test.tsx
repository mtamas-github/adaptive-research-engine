import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "@/api/client";
import { growth } from "@/components/growth";
import { ProjectLayout } from "@/pages/project";

const investigation = {
  id: "a", title: "Route coverage", question: "Which towns have access to weekend services?",
  coverage: "partial", lifecycle: "completed", criteria: 1, executions: 1,
};
const answer = "The timetable includes Saturday services. ".repeat(8) + "Sunday service remains unclear.";
const criterion = {
  investigation_id: "a", criterion_id: "c1", title: "Weekend service", status: "partial",
  text: "Establish how frequently services run on each weekend day.",
};
const gaps = ["First", "Second", "Third", "Last recorded gap"];
const doc = {
  id: "pipeline:summary", type: "summary", title: investigation.question, run_id: "run-a",
  investigation_id: "a", investigation_title: investigation.title, execution: 1, available: true,
};
const overview = {
  project: { id: "p", name: "Travel" }, workspace: {}, investigations: [investigation],
  criteria: { partial: 1 }, established: [{ ...criterion, answer, evidence: 1 }],
  unanswered: [{ ...criterion, gaps }], documents: [doc], notices: [], open_gap_count: 1, gap_status: { open: 1, closed: 2 }, open_gaps: [], report_count: 4,
  next: [], continuations: [], ready_to_close: [], active_runs: [], active_jobs: [], recent_runs: [],
};
const finding = {
  evidence_id: "e1", text: "A recorded claim", verification: "verified", kind: "fact",
  source: { url: "https://example.org", title: "Timetable" }, excerpt: "Stored excerpt",
};

function setup(path = "") {
  const get = vi.spyOn(api, "get").mockImplementation(async (url) => {
    switch (url.split("?")[0]) {
      case "/projects/p":
      case "/projects/other":
        return overview;
      case "/projects/p/metrics":
        return {
          completed_searches: 32, dispatches: { fetch: 23, writer: 7 },
          verification: { verified: 5 }, contradictions: { open: 1 },
          activity: [{ date: "2026-12-01", documents: 12, claims: 18, verified: 5 }],
        };
      case "/projects/p/plans":
        return [{ id: "rev", status: "approved", revision: 2, investigations: 1 }];
      case "/plans/rev":
        return {
          id: "rev", project_id: "p", jobs: [], states: [{ key: "route", investigation_id: "a" }],
          revision: 2, investigations: 1,
          content: { investigations: [{ key: "route", title: "Service reach", status: "approved", depends_on: [], criteria: [{ id: "c1", text: criterion.text }] }] },
        };
      case "/projects/p/findings":
      case "/projects/other/findings":
        return { items: [finding], counts: { verified: 1 }, total: 51 };
      case "/projects/p/sources":
        return { items: [{ id: "s1", title: "Bus schedules", publisher: "Town hall", url: "https://example.org/schedules",
          retrieval_status: "retrieved", verified_evidence: 2, versions: 3 }], total: 1 };
      case "/projects/p/gaps":
        return [{ id: "g", investigation_id: "a", status: "open", text: "A plan gap", reason: "Gap details", queued_searches: [], queued_links: [] }];
      case "/projects/p/documents":
        return [doc, { ...doc, id: "report", type: "report" }];
      case "/projects/p/documents/pipeline%3Asummary":
        return { ...doc, markdown: "## Recorded document\n\nOriginal body." };
      case "/projects/p/consolidation":
        return {
          investigations: [{ ...investigation, criteria: [{ ...criterion, id: "c1", gaps, answer, evidence_ids: ["e1", "e2"] }] }],
          assessments: [], unique_evidence_cited: 1, unique_verified_claims_cited: 1,
        };
      case "/evidence/e2":
        return { ...finding, source_detail: {}, passage: { text: "Second passage" }, other_evidence: [] };
      case "/evidence/e1":
        return { ...finding, source_detail: {}, passage: { text: "Recorded passage" }, other_evidence: [] };
      default: throw new Error(url);
    }
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/projects/p" + path]}>
        <Link to="/projects/other/knowledge">Other project</Link>
        <Routes><Route path="/projects/:pid/*" element={<ProjectLayout />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  return {
    get, user,
    link: async (name: string) => user.click(await screen.findByRole("link", { name })),
    click: async (name: string | RegExp) => user.click(await screen.findByRole("button", { name })),
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  sessionStorage.clear();
});

describe("Reading recorded research", () => {
  it("merges partial answers once and restores independent disclosures after navigation", async () => {
    const { click, link } = setup();
    await screen.findByRole("link", { name: investigation.title });
    expect(screen.queryByText(investigation.question)).toBeNull();
    expect(screen.queryByText(answer)).toBeNull();
    expect(screen.queryByText(gaps[3])).toBeNull();
    await click("Findings (1)");
    await click("Criteria (1)");
    await click("Outstanding gaps (4)");
    expect(screen.getByText(answer)).toBeVisible();
    expect(screen.getByText(gaps[3])).toBeVisible();
    await click(/Weekend service/);
    await link("Knowledge");
    await link("Overview");
    expect(await screen.findByText(/Establish how frequently/)).toBeVisible();
    for (const name of ["Findings (1)", "Criteria (1)", "Outstanding gaps (4)"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute("aria-expanded", "true");
    }
    await click("Details");
    expect(within(screen.getByRole("dialog")).getByText(investigation.question)).toBeVisible();
  });

  it("opens cited evidence on demand and returns to the expanded criterion", async () => {
    const { get, click, user } = setup("/consolidation");
    await click("Criteria (1)");
    await click(/Weekend service/);
    expect(get).not.toHaveBeenCalledWith("/evidence/e1");
    await click("Evidence (2)");
    const panel = within(await screen.findByRole("dialog"));
    expect(await panel.findByText("Recorded passage")).toBeVisible();
    expect(panel.getByRole("link", { name: "Open full page" })).toHaveAttribute("href", "/evidence/e1");
    expect(get).not.toHaveBeenCalledWith("/evidence/e2");
    await user.selectOptions(panel.getByLabelText("Cited evidence"), "e2");
    expect(await panel.findByText("Second passage")).toBeVisible();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Evidence (2)" })).toHaveFocus();
    expect(screen.getByText(answer)).toBeVisible();
  });

  it("retains project-specific search, verification, page and row state", async () => {
    const { click, link, user, get } = setup("/knowledge");
    await user.type(await screen.findByLabelText("Search findings"), "town");
    await user.selectOptions(screen.getByLabelText("Verification"), "");
    await click("A recorded claim");
    await click("Next page");
    await link("Sources");
    await user.type(await screen.findByLabelText("Search sources"), "bus");
    await link("Findings");
    expect(await screen.findByText("Stored excerpt")).toBeVisible();
    expect(screen.getByLabelText("Search findings")).toHaveValue("town");
    expect(screen.getByLabelText("Verification")).toHaveValue("");
    expect(get).toHaveBeenCalledWith("/projects/p/findings?offset=50&limit=50&q=town");
    await link("Other project");
    expect(await screen.findByLabelText("Search findings")).toHaveValue("");
    expect(screen.getByLabelText("Verification")).toHaveValue("verified");
    expect(screen.queryByText("Stored excerpt")).toBeNull();
  });

  it("keeps full source details and the original external link accessible", async () => {
    const { click, link, user } = setup("/knowledge/sources");
    await user.type(await screen.findByLabelText("Search sources"), "bus");
    expect(await screen.findByRole("link", { name: "Town hall" })).toHaveAttribute("href", "https://example.org/schedules");
    expect(screen.queryByText("Versions")).toBeNull();
    await click("Bus schedules");
    await link("Findings");
    await link("Sources");
    expect(await screen.findByText("Versions")).toBeVisible();
    expect(screen.getByLabelText("Search sources")).toHaveValue("bus");
    expect(screen.getByRole("link", { name: "https://example.org/schedules" })).toBeVisible();
  });

  it("restores the gap filter and inline details, while the open count links to open gaps", async () => {
    const { click, link, user } = setup("/knowledge/gaps");
    await click("A plan gap");
    expect(screen.getByText("Gap details")).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Gap status"), "closed");
    await link("Sources");
    await link("Knowledge gaps");
    expect(screen.getByLabelText("Gap status")).toHaveValue("closed");
    await link("Overview");
    await link("Open plan gaps 1");
    expect(await screen.findByText("Gap details")).toBeVisible();
  });

  it("keeps the document, library filters and folder choices while reading", async () => {
    const { click, link, user } = setup();
    await link("Executive summary");
    expect(await screen.findByText("Original body.")).toBeVisible();
    await click("Details");
    expect(screen.getByRole("link", { name: "run-a" })).toHaveAttribute("href", "/runs/run-a");
    await click("Close");
    await user.type(screen.getByLabelText("Search documents"), "towns");
    await user.selectOptions(screen.getByLabelText("Document type"), "summary");
    await click(/Execution 1/);
    await link("Overview");
    await link("Documents");
    expect(await screen.findByText("Original body.")).toBeVisible();
    expect(screen.getByLabelText("Search documents")).toHaveValue("towns");
    expect(screen.getByLabelText("Document type")).toHaveValue("summary");
    expect(screen.getByRole("button", { name: /Execution 1/ })).toHaveAttribute("aria-expanded", "false");
    await click("Hide documents");
    expect(screen.queryByLabelText("Search documents")).toBeNull();
    await click("Show documents");
    expect(screen.getByLabelText("Search documents")).toHaveValue("towns");
  });
});

describe("Project visuals", () => {
  it("uses recorded project metrics and keeps the chart choice when returning", async () => {
    const { click, user, link } = setup();
    expect(await screen.findByRole("link", { name: "Searches 32" })).toHaveAttribute("href", "/projects/p/resources");
    expect(screen.getByRole("link", { name: "Source documents 12" })).toBeVisible();
    expect(screen.getByRole("img", { name: "0 answered, 1 partial, 0 remaining" })).toBeVisible();
    await user.selectOptions(screen.getByLabelText("Activity chart"), "calls");
    expect(screen.getByText("writer")).toBeVisible();
    await click("Hide charts");
    await link("Knowledge");
    await link("Overview");
    expect(screen.queryByText("Research pipeline")).toBeNull();
    await click("Show charts");
    expect(screen.getByLabelText("Activity chart")).toHaveValue("calls");
    await link("Verified findings 5");
    expect(screen.getByLabelText("Verification")).toHaveValue("verified");
  });

  it("links a plan criterion to its recorded gaps and evidence by identifier", async () => {
    const { click } = setup("/plans");
    await click("Service reach");
    await click(/Weekend service/);
    expect(screen.getByText("Last recorded gap")).toBeVisible();
    await click("Evidence (2)");
    expect(await screen.findByText("Recorded passage")).toBeVisible();
  });

  it("accumulates each measure independently and preserves the recorded daily values", () => {
    const days = [
      { date: "2026-01-01", documents: 5, claims: 2, verified: 0 },
      { date: "2026-01-03", documents: 0, claims: 3, verified: 4 },
    ];
    expect(growth(days)).toEqual([days[0], { date: "2026-01-03", documents: 5, claims: 5, verified: 4 }]);
    expect(days[1].claims).toBe(3);
    expect(growth([])).toEqual([]);
  });
});
