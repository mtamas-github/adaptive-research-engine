import { describe, expect, it } from "vitest";
import type { DocumentOut } from "@/api/client";
import { docLabel, groupDocuments } from "@/pages/documents";

const doc = (over: Partial<DocumentOut>): DocumentOut => ({
  id: "x",
  type: "report",
  title: "Full question?",
  run_id: null,
  investigation_id: null,
  investigation_title: null,
  execution: null,
  adopted: false,
  run_kind: null,
  date: null,
  report_state: null,
  available: true,
  note: null,
  ...over,
});

describe("groupDocuments", () => {
  it("groups by investigation, then execution, newest first, with readable labels", () => {
    const groups = groupDocuments([
      doc({ id: "a-r1", type: "report", run_id: "r1", investigation_id: "A", investigation_title: "Alpha", execution: 1, adopted: true, date: "2026-12-10" }),
      doc({ id: "a-s2", type: "summary", run_id: "r2", investigation_id: "A", investigation_title: "Alpha", execution: 2, date: "2026-12-12" }),
      doc({ id: "a-d2", type: "dossier", run_id: "r2", investigation_id: "A", investigation_title: "Alpha", execution: 2, date: "2026-12-12" }),
      doc({ id: "a-r2", type: "report", run_id: "r2", investigation_id: "A", investigation_title: "Alpha", execution: 2, date: "2026-12-12" }),
      doc({ id: "a-p", type: "programme_summary", investigation_id: "A", investigation_title: "Alpha", date: "2026-12-12" }),
      doc({ id: "b-r1", type: "report", run_id: "r3", investigation_id: "B", execution: 1, date: "2026-12-11", title: "Beta question?" }),
      doc({ id: "h", type: "historical_report", date: "2026-12-01", title: "old.md" }),
    ]);
    expect(groups.map((g) => g.title)).toEqual(["Alpha", "Beta question?", "Earlier controller records"]);
    const [alpha] = groups;
    expect(alpha.summaries.map((d) => d.id)).toEqual(["a-p"]);
    expect(alpha.executions.map((e) => [e.number, e.adopted])).toEqual([[2, false], [1, true]]);
    expect(alpha.executions[0].docs.map((d) => docLabel(d.type))).toEqual([
      "Executive summary",
      "Detailed research report",
      "Technical dossier",
    ]);
  });
});
