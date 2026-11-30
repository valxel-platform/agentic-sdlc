import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api, type SupportDetail } from "../api";
import { MemoryRouter } from "react-router-dom";
import { SupportPage } from "./Support";

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  const mocked = Object.fromEntries(Object.keys(actual.api).map((k) => [k, vi.fn()]));
  return { ...actual, api: mocked };
});

const grafana = {
  to: "grafana" as const,
  label: "Dashboards",
  detail: "Grafana: requests, errors and latency per route",
  href: "/api/support/open?product=FARM&to=grafana",
  role: "Viewer" as const,
};

function detail(over: Partial<SupportDetail> = {}): SupportDetail {
  return { product: "FARM", links: [grafana], grafana_role: "Viewer", mlflow: false, ...over };
}

function renderPage(url = "/support") {
  return render(
    <MemoryRouter initialEntries={[url]}>
      <SupportPage />
    </MemoryRouter>,
  );
}

describe("SupportPage", () => {
  beforeEach(() => {
    vi.mocked(api.support).mockResolvedValue({
      products: [{ product: "FARM", name: "Farm", links: [grafana] }],
      configured: true,
    });
  });
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("opens a product's Grafana in a new window, through the tool", async () => {
    vi.mocked(api.supportProduct).mockResolvedValue(detail());
    renderPage();
    const link = await screen.findByRole("link", { name: /open dashboards/i });
    expect(link.getAttribute("href")).toBe("/api/support/open?product=FARM&to=grafana");
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toContain("noopener");
    expect(await screen.findByText(/only for groups a workspace admin allows/)).toBeTruthy();
    expect(screen.queryByText(/who may open agent traces/i)).toBeNull();
  });

  it("lets an admin choose who may open agent traces", async () => {
    vi.mocked(api.supportProduct).mockResolvedValue(
      detail({
        grafana_role: "Editor",
        settings: {
          scope: "wrkspc-shared",
          shared_by: ["FARM", "GARDEN"],
          mlflow_groups: [],
          version: 0,
          groups: [
            { slug: "support", name: "Support" },
            { slug: "on-call", name: "On-call" },
          ],
        },
      }),
    );
    vi.mocked(api.setSupport).mockResolvedValue({
      scope: "wrkspc-shared",
      mlflow_groups: ["support"],
      version: 1,
      groups: [],
    });
    renderPage();
    const save = await screen.findByRole("button", { name: "Save trace access" });
    expect(screen.getByText(/FARM, GARDEN/)).toBeTruthy();
    expect((save as HTMLButtonElement).disabled).toBe(true);
    await userEvent.click(screen.getByLabelText("Support"));
    await userEvent.click(save);
    await waitFor(() => expect(api.setSupport).toHaveBeenCalledWith("FARM", ["support"]));
    expect(await screen.findByText(/from their next sign-in/)).toBeTruthy();
  });

  it("says who to ask when there's nothing to support", async () => {
    vi.mocked(api.support).mockResolvedValue({ products: [], configured: false });
    renderPage();
    expect(await screen.findByText("No products to support")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toMatch(/isn't set up/);
  });
  it("reads a product's logs and looks up a request's trace", async () => {
    vi.mocked(api.supportProduct).mockResolvedValue(
      detail({
        observe: {
          components: ["farm-api"],
          environments: ["staging", "production"],
          logs: true,
          traces: true,
        },
      }),
    );
    vi.mocked(api.supportLogs).mockResolvedValue({
      component: "farm-api",
      env: "production",
      minutes: 60,
      available: true,
      lines: ["GET /orders 200", "POST /orders 500"],
    });
    vi.mocked(api.supportTrace).mockResolvedValue({
      trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
      env: "production",
      available: true,
      summary: {
        spans: 2,
        errors: 2,
        request: { name: "POST /orders", duration_ms: 900, status: "error" },
        failed_at: { name: "INSERT orders", duration_ms: 850 },
      },
      spans: [
        { span_id: "a", parent: null, name: "POST /orders", duration_ms: 900, status: "error" },
        { span_id: "b", parent: "a", name: "INSERT orders", duration_ms: 850, status: "error" },
      ],
    });
    const user = userEvent.setup();
    renderPage();
    await user.click(await screen.findByRole("button", { name: /read logs/i }));
    expect(vi.mocked(api.supportLogs)).toHaveBeenCalledWith("FARM", {
      component: "farm-api",
      env: "production",
      minutes: 60,
      search: "",
      until: "",
    });
    expect((await screen.findByLabelText("Log lines")).textContent).toContain("POST /orders 500");

    await user.type(screen.getByLabelText(/request trace id/i), "not-a-trace");
    await user.click(screen.getByRole("button", { name: /look up/i }));
    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(vi.mocked(api.supportTrace)).not.toHaveBeenCalled();
    await user.clear(screen.getByLabelText(/request trace id/i));
    await user.type(screen.getByLabelText(/request trace id/i), "4bf92f3577b34da6a3ce929d0e0e4736");
    await user.click(screen.getByRole("button", { name: /look up/i }));
    expect(await screen.findByText(/failed at/i)).toBeTruthy();
    expect(screen.getByLabelText("Request trace").textContent).toContain("INSERT orders");
  });

  it("says why log lines are closed when the product's data isn't general", async () => {
    vi.mocked(api.supportProduct).mockResolvedValue(
      detail({
        observe: { components: ["shop-api"], environments: ["production"], logs: false, traces: true },
      }),
    );
    renderPage();
    expect(await screen.findByText(/log lines can carry customer data/i)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /read logs/i })).toBeNull();
    expect(screen.getByRole("button", { name: /look up/i })).toBeTruthy();
  });
  it("opens a dashboard panel's window of logs from its link", async () => {
    vi.mocked(api.supportProduct).mockResolvedValue(
      detail({
        observe: {
          components: ["farm-api", "farm-web"],
          environments: ["staging", "production"],
          logs: true,
          traces: true,
        },
      }),
    );
    vi.mocked(api.supportLogs).mockResolvedValue({
      component: "farm-web",
      env: "staging",
      minutes: 30,
      available: true,
      lines: ["GET / 200"],
    });
    renderPage("/support?product=FARM&component=farm-web&env=staging&from=1764498200000&to=1764500000000");
    await waitFor(() =>
      expect(vi.mocked(api.supportLogs)).toHaveBeenCalledWith("FARM", {
        component: "farm-web",
        env: "staging",
        minutes: 30,
        search: "",
        until: "1764500000000",
      }),
    );
    expect(await screen.findByText(/the dashboard's window/i)).toBeTruthy();
  });
});
