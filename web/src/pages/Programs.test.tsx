import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api, type Program, type ProgramSummary } from "../api";
import { ProgramsPage } from "./Programs";

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  const mocked = Object.fromEntries(Object.keys(actual.api).map((k) => [k, vi.fn()]));
  return { ...actual, api: mocked };
});

type MockFn = { mockResolvedValue: (v: unknown) => unknown; mockRejectedValue: (e: unknown) => unknown };

const summary: ProgramSummary = {
  id: "ESTATE-PRG-1",
  title: "Checkout v2",
  workspace: "wrkspc-shared",
  status: "waiting",
  steps: 4,
  waves_left: 3,
  created_by: "priya",
  running: false,
};

const program: Program = {
  id: "ESTATE-PRG-1",
  title: "Checkout v2",
  workspace: "wrkspc-shared",
  status: "waiting",
  request: "One checkout for crops and goods",
  waves: [["farm", "shop-expand-orders-api"], ["farm-migrate-orders-api"], ["shop-contract-orders-api"]],
  shipped: [],
  steps: [
    {
      id: "shop-expand-orders-api",
      domain: "shop",
      kind: "expand",
      what: "Serve orders v2 beside the old orders-api",
      contract: "orders-api",
      needs: [],
      product_id: "SHOP",
      initiative: "SHOP-INI-1",
      initiative_status: "awaiting_approval",
      release: "",
      release_status: "",
      where: "this wave",
      blocked_on: [{ gate: "g0", approvers: ["acme-shop/product-owners"] }],
    },
    {
      id: "farm-migrate-orders-api",
      domain: "farm",
      kind: "migrate",
      what: "Move to the new orders-api",
      contract: "orders-api",
      needs: ["shop-expand-orders-api"],
      product_id: "FARM",
      initiative: "",
      initiative_status: "",
      release: "",
      release_status: "",
      where: "later",
      blocked_on: [],
    },
  ],
  releases: {},
  approved_by: "",
  findings: [],
  record_pr: "https://github.com/acme-estate/estate-governance/pull/1",
  pending: [
    {
      interrupt_id: "i-1",
      type: "external",
      wait: "program_children",
      label: "Waiting for each domain to accept",
    },
  ],
};

function at(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/programs" element={<ProgramsPage />} />
        <Route path="/programs/:id" element={<ProgramsPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("ProgramsPage", () => {
  beforeEach(() => {
    for (const fn of Object.values(api)) (fn as unknown as MockFn).mockRejectedValue(new Error("not mocked"));
  });
  afterEach(cleanup);

  it("lists the programs the person can see", async () => {
    (api.programs as unknown as MockFn).mockResolvedValue([summary]);
    at("/programs");
    expect(await screen.findByRole("link", { name: "Checkout v2" })).toHaveAttribute(
      "href",
      "/programs/ESTATE-PRG-1",
    );
    expect(screen.getByText("Waiting for domains")).toBeInTheDocument();
    expect(screen.getByText(/4 steps, 3 waves to go/)).toBeInTheDocument();
  });

  it("says when there are none", async () => {
    (api.programs as unknown as MockFn).mockResolvedValue([]);
    at("/programs");
    expect(await screen.findByText(/No programs yet/)).toBeInTheDocument();
  });

  it("shows each domain's share, where it is and who it waits on", async () => {
    (api.program as unknown as MockFn).mockResolvedValue(program);
    at("/programs/ESTATE-PRG-1");
    expect(await screen.findByRole("heading", { name: "Checkout v2" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "SHOP-INI-1" })).toHaveAttribute(
      "href",
      "/initiatives/SHOP-INI-1",
    );
    expect(screen.getByText("G0: acme-shop/product-owners")).toBeInTheDocument();
    expect(screen.getByText("Not asked yet")).toBeInTheDocument();
    expect(screen.getByText("After shop-expand-orders-api")).toBeInTheDocument();
    expect(
      screen.getByText(/0 of 2 steps shipped; 3 waves to go. Blocked: shop-expand-orders-api./),
    ).toBeInTheDocument();
    expect(screen.getByText("Waiting for each domain to accept")).toBeInTheDocument();
  });

  it("shows why it can't load", async () => {
    (api.program as unknown as MockFn).mockRejectedValue(new Error("Unknown program ESTATE-PRG-9"));
    at("/programs/ESTATE-PRG-9");
    expect(await screen.findByRole("alert")).toHaveTextContent("Unknown program ESTATE-PRG-9");
  });
});
