import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ToolCaseProposal } from "../api";
import { apiMock, resetApiMock } from "../test/apiMock";
import { ToolCaseInbox } from "./Evals";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

const flagged: ToolCaseProposal = {
  id: "c2",
  product_id: "FARM",
  feature_id: "FARM-FEAT-2",
  phase: "spec",
  status: "passed",
  label: { decision: "revise" },
  why: ["critic_false_pass"],
  flagged_at: "2026-12-16T10:00:00Z",
  output: "# Spec",
};

describe("ToolCaseInbox", () => {
  beforeEach(() => resetApiMock());

  it("shows nothing when nothing is flagged", async () => {
    const { container } = render(<ToolCaseInbox />);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });

  it("asks why before a reject, and relabels to what people should have decided", async () => {
    apiMock.toolCaseProposals.mockResolvedValue([flagged]);
    apiMock.curateToolCase.mockResolvedValue({});
    render(<ToolCaseInbox />);
    expect(await screen.findByText(/the critic passed it; people sent it back/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Say why.");
    expect(apiMock.curateToolCase).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Reason for FARM-FEAT-2 spec"), "people were right");
    await userEvent.click(screen.getByRole("button", { name: "Relabel" }));
    expect(apiMock.curateToolCase).toHaveBeenCalledWith("c2", "relabel", "people were right", "approve");
  });
});
