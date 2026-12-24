import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { api, type Me } from "../api";
import { ConnectionsPage } from "./Connections";

vi.mock("../api", async () => {
  const actual = await vi.importActual<typeof import("../api")>("../api");
  return { ...actual, api: { impact: vi.fn(), askDomain: vi.fn() } };
});

const lanes = [
  { id: "SHOP", name: "Shop" },
  { id: "FARM", name: "Farm" },
];
const show = (over: object = { lanes }) =>
  render(
    <MemoryRouter>
      <ConnectionsPage me={{ login: "ada", ...over } as unknown as Me} />
    </MemoryRouter>,
  );
const source = { repo: "acme/gov", path: "catalog.yaml", commit: "abc" };

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe("ConnectionsPage", () => {
  it("shows what a change affects, why, and what isn't known", async () => {
    vi.mocked(api.impact).mockResolvedValue({
      target: { kind: "repo", id: "acme/api", title: "" },
      summary: "1 thing affected directly, 0 through it; 1 thing not known",
      direct: [
        {
          kind: "repo",
          id: "acme/web",
          title: "The web app",
          because: [{ type: "calls", label: "implemented", note: "GET /x", source }],
        },
      ],
      indirect: [],
      domains: [],
      holds: [],
      unknown: ["SHOP: no API contract: acme/old"],
      as_of: [],
    });
    show();
    await userEvent.type(screen.getByLabelText(/A repo, rule/), "api");
    await userEvent.click(screen.getByLabelText(/Also ask/));
    await userEvent.click(screen.getByRole("button", { name: "Show impact" }));
    expect(await screen.findByText("acme/web")).toBeVisible();
    expect(
      screen.getByText(/it calls it \(GET \/x\)\. In place today.*acme\/gov\/catalog\.yaml/),
    ).toBeVisible();
    expect(screen.getByText("SHOP: no API contract: acme/old")).toBeVisible();
    expect(api.impact).toHaveBeenCalledWith("SHOP", "api", true);
  });

  it("shows a domain's answers with their label, what's left and what couldn't be read", async () => {
    vi.mocked(api.askDomain).mockResolvedValue({
      product: "FARM",
      question: "limit",
      answers: [
        { id: "", kind: "rule", text: "Limit is 200", label: "observed", where: "acme/x", commit: "" },
      ],
      more: 3,
      unread: ["architecture: couldn't be read"],
    });
    show();
    await userEvent.selectOptions(screen.getByLabelText("Product"), "FARM");
    await userEvent.type(screen.getByLabelText(/What do you want/), "limit");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText("Limit is 200")).toBeVisible();
    expect(screen.getByText("Observed, not approved")).toBeVisible();
    expect(screen.getByText(/3 more match/)).toBeVisible();
    expect(screen.getByText("architecture: couldn't be read")).toBeVisible();
    expect(api.askDomain).toHaveBeenCalledWith("FARM", "limit");
  });

  it("says when nothing matches, when a lookup fails, and when there is no product", async () => {
    vi.mocked(api.askDomain).mockResolvedValue({
      product: "",
      question: "",
      answers: [],
      more: 0,
      unread: [],
    });
    vi.mocked(api.impact).mockRejectedValue(new Error("Nothing in the record is called zz"));
    show({ lanes: lanes.slice(0, 1) });
    await userEvent.type(screen.getByLabelText(/What do you want/), "zz");
    await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    expect(await screen.findByText(/Nothing in its record matches/)).toBeVisible();
    await userEvent.type(screen.getByLabelText(/A repo, rule/), "zz");
    await userEvent.click(screen.getByRole("button", { name: "Show impact" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing in the record is called zz");
    cleanup();
    show({ lanes: [] });
    expect(screen.getByText(/You aren't a member/)).toBeVisible();
  });
});
