import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { RuleProposal, RuleProposals } from "../api";
import { RuleProposalsPanel, useRuleAnswers } from "./RuleProposals";

const row = (n: number, more: Partial<RuleProposal> = {}): RuleProposal => ({
  id: `R${n}`,
  key: `k${n}`,
  area: "billing",
  impact: "normal",
  statement: `Rule ${n}`,
  why: `Because ${n}`,
  source: "practice: clinics",
  kind: "practice",
  ask: "",
  conflicts: [],
  answered: null,
  outside: false,
  support: [],
  lost: [],
  who: "",
  ...more,
});

function Harness({ p }: { p: RuleProposals }) {
  const r = useRuleAnswers("i1", p);
  return (
    <>
      <RuleProposalsPanel proposals={p} answers={r.answers} left={r.left} onAnswer={r.answer} />
      <output>{JSON.stringify(r.ready)}</output>
    </>
  );
}
const four: RuleProposals = {
  rows: [row(1, { impact: "high" }), row(2), row(3), row(4, { impact: "high" })],
  open: [{ statement: "Late fees are capped", from: "CLN-FEAT-1", who: "Ana" }],
  must_answer: ["R1", "R4"],
  late: false,
};

describe("RuleProposalsPanel", () => {
  beforeEach(() => localStorage.clear());

  it("asks three at a time, chooses nothing, and always names the costly ones left", () => {
    render(<Harness p={four} />);
    expect(screen.getAllByLabelText("Keep")).toHaveLength(3);
    screen.getAllByRole("radio").forEach((r) => expect(r).not.toBeChecked());
    expect(screen.getByText("Rule 4")).toBeInTheDocument(); // on the next page, but listed as left
    expect(screen.getByText(/Late fees are capped/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getAllByLabelText("Keep")).toHaveLength(1);
  });

  it("needs words to change one and a name when not sure", () => {
    render(<Harness p={{ ...four, rows: [row(1, { impact: "high" })], must_answer: ["R1"], open: [] }} />);
    fireEvent.click(screen.getByLabelText("Not sure"));
    expect(screen.getByText(/answer these first/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Who should decide it?"), { target: { value: "Ana" } });
    expect(screen.queryByText(/answer these first/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Change the words"));
    fireEvent.change(screen.getByLabelText("The rule, in your words"), { target: { value: "" } });
    expect(screen.getByText(/answer these first/)).toBeInTheDocument();
  });

  it("keeps the answers when the person comes back", () => {
    const first = render(<Harness p={four} />);
    fireEvent.click(screen.getAllByLabelText("Keep")[0]);
    first.unmount();
    render(<Harness p={four} />);
    expect(screen.getAllByLabelText("Keep")[0]).toBeChecked();
  });

  it("shows what a rule replaces and what was answered before", () => {
    const p = {
      rows: [
        row(1, {
          conflicts: [{ id: "BR-CLN-1", statement: "Old" }],
          answered: { answer: "drop" as const, by: "maria" },
          source: "regulation: https://example.org/rule",
          kind: "regulation",
          outside: true,
        }),
      ],
      open: [],
      must_answer: [],
      late: false,
    };
    render(<Harness p={p} />);
    expect(screen.getByText(/replaces BR-CLN-1: Old/)).toBeInTheDocument();
    expect(screen.getByText(/Answered before by maria: Not a rule here/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Check the source" })).toHaveAttribute(
      "href",
      "https://example.org/rule",
    );
  });

  it("says a source isn't verified until the person says they read it, and again after changing the words", () => {
    const p = { rows: [row(1, { outside: true, kind: "network" })], open: [], must_answer: [], late: false };
    render(<Harness p={p} />);
    expect(screen.getByText("Not verified")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Change the words"));
    fireEvent.click(screen.getByRole("checkbox"));
    expect(screen.getByRole("checkbox")).toBeChecked();
    fireEvent.change(screen.getByLabelText("The rule, in your words"), { target: { value: "The opposite" } });
    expect(screen.getByRole("checkbox")).not.toBeChecked();
  });

  it("isn't verified while one of its citations leads nowhere", () => {
    const support = [{ id: "E1", claim: "Notes stay", confidence: "high", url: "https://example.org/act" }];
    const p = {
      rows: [row(1, { outside: true, support, lost: ["E99"] })],
      open: [],
      must_answer: [],
      late: false,
    };
    render(<Harness p={p} />);
    expect(screen.getByText(/It cites E99/)).toBeInTheDocument();
    expect(screen.getByText("Not verified")).toBeInTheDocument();
  });

  it("shows what the research says, and what was left open before", () => {
    const support = [{ id: "E1", claim: "Notes stay", confidence: "high", url: "https://example.org/act" }];
    const p = {
      rows: [row(1, { outside: true, support, who: "Ana" })],
      open: [],
      must_answer: ["R1"],
      late: true,
    };
    render(<Harness p={p} />);
    expect(screen.getByText(/The research says: Notes stay/)).toBeInTheDocument();
    expect(screen.queryByText("Not verified")).not.toBeInTheDocument();
    expect(screen.getByText("Rules still open")).toBeInTheDocument();
    expect(screen.getByText(/waiting for Ana/)).toBeInTheDocument();
  });
});
