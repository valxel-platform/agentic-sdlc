import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api, type Me, type Mapping } from "../api";
import { MappingsPage } from "./Mappings";

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  const mocked = Object.fromEntries(Object.keys(actual.api).map((k) => [k, vi.fn()]));
  return { ...actual, api: mocked };
});

type MockFn = { mockResolvedValue: (v: unknown) => unknown; mockRejectedValue: (e: unknown) => unknown };

const admin = {
  login: "ada",
  name: "Ada",
  avatar_url: "",
  orgs: [],
  teams: [],
  lanes: [],
  roles: { "wrkspc-a": "admin" },
} as Me;
const member = { ...admin, roles: { "wrkspc-a": "member" } } as Me;

const mapping: Mapping = {
  id: "ESTATE-MAP-1",
  title: "Estate Mapper 3 repos in acme-orders, acme-pay",
  workspace: "wrkspc-a",
  status: "awaiting_approval",
  repos: ["acme-orders/orders", "acme-orders/web", "acme-pay/ledger"],
  prefix: "acme-",
  estate_org: "acme-estate",
  estate_repo: "acme-estate/estate-governance",
  batch: 0,
  delta: { new: ["pay"], changed: { orders: ["acme-orders/web"] }, unchanged: [] },
  job: { stage: "done" },
  record: {},
  domains: [
    {
      id: "orders",
      org: "acme-orders",
      repos: ["acme-orders/orders"],
      depends_on: ["pay"],
      level: "L0",
      record_supports: "L1",
    },
    {
      id: "pay",
      org: "acme-pay",
      repos: ["acme-pay/ledger"],
      depends_on: [],
      level: "L0",
      record_supports: "",
    },
  ],
  pending: [
    {
      interrupt_id: "i",
      type: "gate",
      gate: "domains",
      approvers: ["group:wrkspc-a/architecture"],
      allowed: ["approve", "abort"],
      needs: ["estate_org"],
    },
  ],
};

function at(path: string, me: Me) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/mappings" element={<MappingsPage me={me} />} />
        <Route path="/mappings/:id" element={<MappingsPage me={me} />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("MappingsPage", () => {
  beforeEach(() => {
    for (const fn of Object.values(api)) (fn as unknown as MockFn).mockRejectedValue(new Error("not mocked"));
  });
  afterEach(cleanup);

  it("lets a workspace admin ask to map repos", async () => {
    (api.mappings as unknown as MockFn).mockResolvedValue([]);
    (api.mappingCoverage as unknown as MockFn).mockResolvedValue([]);
    (api.startMapping as unknown as MockFn).mockResolvedValue({ mapping_id: "ESTATE-MAP-2" });
    at("/mappings", admin);
    expect(await screen.findByText("No estate mappings yet.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Repos/), {
      target: { value: "acme-orders/orders\nacme-pay/ledger" },
    });
    fireEvent.change(screen.getByLabelText(/Prefix/), { target: { value: "acme-" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask to map them" }));
    await waitFor(() =>
      expect(api.startMapping).toHaveBeenCalledWith({
        workspace: "wrkspc-a",
        repos: ["acme-orders/orders", "acme-pay/ledger"],
        prefix: "acme-",
        estate_org: "",
      }),
    );
  });

  it("lets an architect start the next batch, listing what's already mapped", async () => {
    (api.mappings as unknown as MockFn).mockResolvedValue([]);
    (api.mappingCoverage as unknown as MockFn).mockResolvedValue([
      { repo: "acme-pay/ledger", mapping: "ESTATE-MAP-1" },
    ]);
    at("/mappings", { ...member, groups: ["wrkspc-a/architecture"] } as Me);
    expect(await screen.findByText(/1 repos already mapped in wrkspc-a/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Ask to map this batch" })).toBeInTheDocument();
    expect(api.mappingCoverage).toHaveBeenCalledWith("wrkspc-a");
  });

  it("lets an admin set up a raised domain by starting its inception", async () => {
    (api.mappings as unknown as MockFn).mockResolvedValue([]);
    (api.mappingCoverage as unknown as MockFn).mockResolvedValue([]);
    (api.domainsToSetUp as unknown as MockFn).mockResolvedValue([
      {
        id: "legacy",
        org: "acme-legacy",
        level: "L2",
        purpose: "Claims for small clinics, filed and tracked",
      },
    ]);
    (api.createInception as unknown as MockFn).mockResolvedValue({ feature_id: "INCEPTION-PRD-3" });
    at("/mappings", admin);
    fireEvent.click(await screen.findByRole("button", { name: "Set up" }));
    fireEvent.click(screen.getByRole("button", { name: "Start its inception" }));
    await waitFor(() =>
      expect(api.createInception).toHaveBeenCalledWith(
        expect.objectContaining({
          workspace: "wrkspc-a",
          domain: "legacy",
          org: "acme-legacy",
          name: "legacy",
        }),
      ),
    );
  });

  it("offers no form to a member who isn't an admin", async () => {
    (api.mappings as unknown as MockFn).mockResolvedValue([]);
    at("/mappings", member);
    expect(await screen.findByText("No estate mappings yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Ask to map them" })).not.toBeInTheDocument();
  });

  it("shows the drafted domains and who approves the map", async () => {
    (api.mapping as unknown as MockFn).mockResolvedValue(mapping);
    at("/mappings/ESTATE-MAP-1", member);
    expect(await screen.findByRole("heading", { name: mapping.title })).toBeInTheDocument();
    expect(screen.getByRole("rowheader", { name: "orders" })).toBeInTheDocument();
    expect(screen.getByText("L0 only")).toBeInTheDocument();
    expect(screen.getByText(/Decided by group:wrkspc-a\/architecture/)).toBeInTheDocument();
    expect(screen.getByText(/acme-estate\/estate-governance/)).toBeInTheDocument();
    expect(screen.getByText(/orders adds acme-orders\/web/)).toBeInTheDocument();
  });

  it("asks for the estate's org before the domain map can be approved", async () => {
    (api.mapping as unknown as MockFn).mockResolvedValue(mapping);
    (api.decide as unknown as MockFn).mockResolvedValue({ accepted: true });
    at("/mappings/ESTATE-MAP-1", member);
    const approve = await screen.findByRole("button", { name: "Approve" });
    expect(approve).toBeDisabled();
    fireEvent.change(screen.getByLabelText(/GitHub org to create the estate in/), {
      target: { value: "acme-estate" },
    });
    fireEvent.click(approve);
    await waitFor(() =>
      expect(api.decide).toHaveBeenCalledWith("ESTATE-MAP-1", "i", {
        decision: "approve",
        estate_org: "acme-estate",
      }),
    );
  });

  it("lets an architect stop a mapping that is reading, and no one else", async () => {
    (api.mapping as unknown as MockFn).mockResolvedValue({ ...mapping, status: "mapping", pending: [] });
    (api.stopMapping as unknown as MockFn).mockRejectedValue(new Error("It may still be reading"));
    at("/mappings/ESTATE-MAP-1", { ...member, groups: ["wrkspc-a/architecture"] } as Me);
    fireEvent.click(await screen.findByRole("button", { name: "Stop reading" }));
    expect(api.stopMapping).toHaveBeenCalledWith("ESTATE-MAP-1");
    expect(await screen.findByText("It may still be reading")).toBeInTheDocument();
    cleanup();
    at("/mappings/ESTATE-MAP-1", admin);
    expect(await screen.findByRole("heading", { name: mapping.title })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop reading" })).not.toBeInTheDocument();
  });
});
