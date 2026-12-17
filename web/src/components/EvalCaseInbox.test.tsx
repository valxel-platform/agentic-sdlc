import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { EvalCase } from "../api";
import { apiMock, resetApiMock } from "../test/apiMock";
import { EvalCaseInbox } from "./Evals";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

function evalCase(over: Partial<EvalCase> = {}): EvalCase {
  return {
    id: "a1b2c3d4e5f6",
    agent: "emr-triage",
    kind: "case",
    rule: "judge: faithful is false",
    task_type: "referral",
    repo: "acme-emr/emr-triage",
    count: 3,
    run_ids: ["r1", "r2", "r3"],
    environment: "production",
    status: "open",
    source: "grader",
    first_seen: "2026-12-14T10:00:00Z",
    last_seen: "2026-12-14T11:00:00Z",
    ...over,
  };
}

describe("EvalCaseInbox", () => {
  beforeEach(() => resetApiMock());

  it("shows nothing when there are no cases", async () => {
    apiMock.evalCases.mockResolvedValue([]);
    const { container } = render(<EvalCaseInbox productId="EMR" />);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });

  it("accepts a case, and asks for a reason before dropping one", async () => {
    const user = userEvent.setup();
    apiMock.evalCases.mockResolvedValue([evalCase()]);
    render(<EvalCaseInbox productId="EMR" />);
    expect(await screen.findByText(/judge: faithful is false/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Drop" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Say why you drop it.");
    expect(apiMock.decideEvalCase).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Accept" }));
    expect(apiMock.decideEvalCase).toHaveBeenCalledWith("EMR", "a1b2c3d4e5f6", "accept", "");
  });

  it("lists decided cases with their pull request", async () => {
    apiMock.evalCases.mockResolvedValue([
      evalCase({
        status: "accepted",
        decided_by: "ann",
        pr: "https://github.com/acme-emr/emr-triage/pull/9",
      }),
    ]);
    render(<EvalCaseInbox productId="EMR" />);
    expect(await screen.findByRole("link", { name: "its pull request" })).toHaveAttribute(
      "href",
      "https://github.com/acme-emr/emr-triage/pull/9",
    );
    expect(screen.getByText("Nothing waiting.")).toBeInTheDocument();
  });
});
