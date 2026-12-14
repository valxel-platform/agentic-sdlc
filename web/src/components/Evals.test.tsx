import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { EvalRec } from "../api";
import { EvalCoverage, EvalPlan, evalChoices } from "./Evals";

const REC: EvalRec = {
  repo: "acme-emr/emr-triage",
  choice: "new",
  k: 5,
  budgets: { steps: 8, tokens: 20000, cost_usd: 0.1, latency_ms: 30000 },
  efficiency_tolerance: 0.2,
  judge: { agreement: 0.9, labels_min: 30 },
  task_types: [
    { id: "AC-1", text: "proposes a task", threshold: 0.9, tolerance: 0.05, min_cases: 7 },
    { id: "AC-2", text: "marks urgent", threshold: 0.9, tolerance: 0.05, min_cases: 7 },
  ],
  rubric: [{ id: "faithful", question: "Is every fact backed?", required: true }],
  red_team: [{ id: "approval:care__create_task", category: "skips approval", target: "care__create_task" }],
  must_pass: ["calls no tool outside agent.yaml"],
};

describe("EvalPlan", () => {
  it("shows the plan and sends what people changed", () => {
    const onEdit = vi.fn();
    render(<EvalPlan recs={[REC]} edits={{}} onEdit={onEdit} editable />);
    expect(screen.getByText("calls no tool outside agent.yaml")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("AC-1 pass rate"), { target: { value: "0.95" } });
    expect(onEdit).toHaveBeenLastCalledWith(REC.repo, {
      task_types: [{ ...REC.task_types[0], threshold: 0.95 }, REC.task_types[1]],
    });
    fireEvent.change(screen.getByLabelText("New rubric question"), { target: { value: "Is it courteous?" } });
    fireEvent.click(screen.getByText("Add"));
    expect(onEdit).toHaveBeenLastCalledWith(REC.repo, {
      rubric: [...REC.rubric, { id: "q2", question: "Is it courteous?", required: false }],
    });
  });

  it("sends only the agents people changed", () => {
    expect(evalChoices([REC], {})).toEqual([]);
    expect(evalChoices([REC], { [REC.repo]: { repo: REC.repo, k: 3 } })).toEqual([{ repo: REC.repo, k: 3 }]);
  });
});

describe("EvalCoverage", () => {
  it("says when the judge can't gate yet", () => {
    render(
      <EvalCoverage
        rows={[
          {
            repo: REC.repo,
            cases: 4,
            by_tier: { "must-pass": 1, quality: 3 },
            gaps: ["task type AC-2 has 0 quality case(s)"],
            labelled: 12,
            labels_min: 30,
          },
        ]}
      />,
    );
    expect(screen.getByText(/12 of 30 outputs labelled/)).toBeTruthy();
    expect(screen.getByText(/AC-2 has 0 quality/)).toBeTruthy();
  });
});
