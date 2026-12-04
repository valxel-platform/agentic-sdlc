import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ObservabilityStatus } from "../api";
import { apiMock, resetApiMock } from "../test/apiMock";
import { MonitoringPanel } from "./Observability";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, api: apiMock };
});

function status(over: Partial<ObservabilityStatus> = {}): ObservabilityStatus {
  return {
    product_id: "FARM",
    components: [
      {
        repo: "acme-farm/farm-field-api",
        template: "http-service",
        version: 1,
        availability_pct: 99.5,
        latency_ms: 500,
      },
    ],
    last_review: {},
    wait_minutes: 0,
    can_review: true,
    ...over,
  };
}

beforeEach(() => resetApiMock());

describe("MonitoringPanel", () => {
  it("shows the targets, and Review now shows what it proposed", async () => {
    const user = userEvent.setup();
    apiMock.observabilityStatus.mockResolvedValue(status());
    apiMock.reviewObservability.mockResolvedValue({
      pr: "https://github.com/acme-farm/farm-governance/pull/12",
      last_review: { at: "2026-12-04T03:00:00Z", by: "ana", changes: 1 },
      changes: [
        {
          repo: "acme-farm/farm-field-api",
          field: "availability_pct",
          from: 99.5,
          to: 99.9,
          why: "It ran at 100% against a 99.5% target.",
          evidence: [],
        },
      ],
    });
    render(<MonitoringPanel productId="FARM" />);
    expect(await screen.findByText("farm-field-api")).toBeInTheDocument();
    expect(screen.getByText(/Not reviewed yet/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Review now" }));
    expect(apiMock.reviewObservability).toHaveBeenCalledWith("FARM");
    expect(await screen.findByText(/1 change proposed in/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "a pull request" })).toHaveAttribute(
      "href",
      "https://github.com/acme-farm/farm-governance/pull/12",
    );
  });

  it("waits out the cooldown, and hides the button from people who can't review", async () => {
    apiMock.observabilityStatus.mockResolvedValue(
      status({ wait_minutes: 7, last_review: { at: "2026-12-04T03:00:00Z", by: "ana", changes: 0 } }),
    );
    const { unmount } = render(<MonitoringPanel productId="FARM" />);
    expect(await screen.findByRole("button", { name: "Review now" })).toBeDisabled();
    expect(screen.getByText(/again in 7 min/)).toBeInTheDocument();
    expect(screen.getByText(/asked for by ana/)).toBeInTheDocument();
    unmount();
    apiMock.observabilityStatus.mockResolvedValue(status({ can_review: false }));
    render(<MonitoringPanel productId="FARM" />);
    await screen.findByText("farm-field-api");
    expect(screen.queryByRole("button", { name: "Review now" })).not.toBeInTheDocument();
  });

  it("shows nothing for a product without a plan", async () => {
    apiMock.observabilityStatus.mockResolvedValue(status({ components: [] }));
    const { container } = render(<MonitoringPanel productId="FARM" />);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });
});
