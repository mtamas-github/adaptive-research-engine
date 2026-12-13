import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AuthorityDialog, CoverageBadge, LifecycleBadge, Markdown } from "@/components/common";
import { usd } from "@/lib/utils";

describe("usd", () => {
  it("never shows a missing amount as zero", () => {
    expect(usd(null)).toBe("—");
    expect(usd(undefined)).toBe("—");
    expect(usd("")).toBe("—");
    expect(usd("0")).toBe("$0.00");
  });
  it("keeps small amounts precise", () => {
    expect(usd("0.0123")).toBe("$0.0123");
  });
});

describe("state badges", () => {
  it("show lifecycle and coverage as separate dimensions", () => {
    render(
      <>
        <LifecycleBadge value="completed" />
        <CoverageBadge value="partial" />
      </>,
    );
    expect(screen.getByTitle("Investigation lifecycle")).toHaveTextContent("completed");
    expect(screen.getByTitle("Research coverage (derived from assessments)")).toHaveTextContent("partial");
  });
});

describe("Markdown", () => {
  it("renders no raw HTML and neutralises unsafe links", () => {
    const { container } = render(
      <Markdown>{'<script>alert(1)</script><img src=x onerror=alert(1)>\n\n[bad](javascript:alert(1)) [good](https://example.org)'}</Markdown>,
    );
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    const links = [...container.querySelectorAll("a")];
    expect(links.find((a) => a.textContent === "bad")?.getAttribute("href") ?? "").toBe("");
    const good = links.find((a) => a.textContent === "good");
    expect(good?.getAttribute("href")).toBe("https://example.org");
    expect(good?.getAttribute("rel")).toContain("noopener");
  });
});

describe("AuthorityDialog", () => {
  const models = [
    { name: "cheap", provider: "openai", model: "m1", requires_approval: false, max_context_chars: 1, max_output_tokens: 1, roles: [] },
    { name: "costly", provider: "openai", model: "m2", requires_approval: true, max_context_chars: 1, max_output_tokens: 1, roles: [] },
  ];

  it("submits only after paid authority is given, with one key per opening", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <AuthorityDialog open onOpenChange={() => {}} title="Run" description="d" cap="1.00" models={models} onSubmit={onSubmit} />,
    );
    const submit = screen.getByRole("button", { name: /authorise and submit/i });
    expect(submit).toBeDisabled();
    expect(screen.getByText("costly")).toBeInTheDocument();
    expect(screen.queryByText("cheap")).toBeNull();
    await user.click(screen.getByRole("checkbox", { name: /costly/i }));
    await user.click(screen.getByRole("checkbox", { name: /i authorise paid provider calls/i }));
    expect(submit).toBeEnabled();
    await user.click(submit);
    await user.click(submit);
    expect(onSubmit).toHaveBeenCalledTimes(2);
    const [first, key1] = onSubmit.mock.calls[0];
    const [, key2] = onSubmit.mock.calls[1];
    expect(first).toEqual({ allow_paid: true, approved_models: ["costly"] });
    expect(key1).toBe(key2);
  });
});
