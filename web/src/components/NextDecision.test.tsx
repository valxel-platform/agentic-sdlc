import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { PendingItem } from "../api";
import { apiMock, resetApiMock } from "../test/apiMock";
import { NextDecision } from "./NextDecision";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

function item(over: Partial<PendingItem>): PendingItem {
  return {
    interrupt_id: "i",
    type: "gate",
    gate: "g1",
    approvers: ["po"],
    can_decide: true,
    cost_usd: 0,
    budget_usd: 1,
    ...over,
  };
}

function renderNext(after = "CLN-1") {
  render(
    <MemoryRouter>
      <NextDecision after={after} />
    </MemoryRouter>,
  );
}

beforeEach(() => resetApiMock());

describe("NextDecision", () => {
  it("links to the next decision waiting on you, skipping the one just made", async () => {
    apiMock.inbox.mockResolvedValue([
      item({ interrupt_id: "a", feature_id: "CLN-1", title: "Just decided" }),
      item({ interrupt_id: "b", feature_id: "CLN-2", title: "Recall reminders", can_decide: false }),
      item({ interrupt_id: "c", feature_id: "FARM-1", title: "Offline crop log", gate: "g6" }),
    ]);
    renderNext();
    const link = await screen.findByRole("link", { name: /Offline crop log/ });
    expect(link).toHaveAttribute("href", "/features/FARM-1");
    expect(apiMock.inbox).toHaveBeenCalledWith(true);
    expect(screen.getByRole("link", { name: "All decisions" })).toHaveAttribute("href", "/inbox");
  });

  it("says when nothing else is waiting", async () => {
    apiMock.inbox.mockResolvedValue([item({ feature_id: "CLN-1" })]);
    renderNext();
    expect(await screen.findByText(/Nothing else is waiting on you/)).toBeInTheDocument();
  });
});
