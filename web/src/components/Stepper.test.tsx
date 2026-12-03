import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import type { Station } from "../api";
import { STAGE_LABELS, Stepper, currentStage, stageOfStation, stageStates } from "./Stepper";

// RTL does not auto-cleanup under vitest with globals: false.
afterEach(cleanup);

// Guard against a loaded shared box timing a test out.
vi.setConfig({ testTimeout: 30000 });

// The smoke test covers stageStates/currentStage basics; this file covers
// the rendered Stepper and the helper combinations the smoke test does not.

function station(key: string, state: Station["state"], kind: Station["kind"] = "phase"): Station {
  return { key, kind, state };
}

function renderStepper(stations: Station[], mini = false) {
  return render(<Stepper stations={stations} mini={mini} />);
}

function stageItem(label: string): HTMLElement {
  const item = screen.getByText(label).closest("li");
  if (!item) throw new Error(`no list item for ${label}`);
  return item;
}

describe("Stepper rendering", () => {
  it("renders the five stages in order", () => {
    renderStepper([]);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(5);
    expect(items.map((li) => li.textContent)).toEqual(["Shape", "Design", "Build", "Ship", "Live"]);
    expect(screen.getByRole("list")).toHaveAttribute("aria-label", "Where this is, from idea to live");
  });

  it("marks every stage todo for an empty rail, with no current step", () => {
    renderStepper([]);
    for (const label of STAGE_LABELS) {
      expect(stageItem(label)).toHaveClass("todo");
      expect(stageItem(label)).not.toHaveAttribute("aria-current");
    }
  });

  it("marks done and current stages and flags the current step", () => {
    renderStepper([
      station("discovery", "done"),
      station("g1", "done", "gate"),
      station("spec", "done"),
      station("g2", "done", "gate"),
      station("design", "current"),
    ]);
    expect(stageItem("Shape")).toHaveClass("done");
    expect(stageItem("Design")).toHaveClass("current");
    expect(stageItem("Design")).toHaveAttribute("aria-current", "step");
    expect(stageItem("Shape")).not.toHaveAttribute("aria-current");
  });

  it("marks a waiting stage and flags it as the current step", () => {
    renderStepper([station("g6", "waiting", "gate")]);
    expect(stageItem("Ship")).toHaveClass("waiting");
    expect(stageItem("Ship")).toHaveAttribute("aria-current", "step");
  });

  it("marks a stopped stage", () => {
    renderStepper([station("build", "stopped"), station("plan", "done")]);
    expect(stageItem("Build")).toHaveClass("stopped");
    expect(stageItem("Build")).not.toHaveAttribute("aria-current");
  });

  it("marks every stage done when the feature is live", () => {
    renderStepper([
      station("discovery", "done"),
      station("spec", "done"),
      station("design", "done"),
      station("build", "done"),
      station("g5", "done", "gate"),
      station("release", "done"),
      station("operate", "done"),
    ]);
    for (const label of STAGE_LABELS) {
      expect(stageItem(label)).toHaveClass("done");
    }
  });

  it("treats skipped stations as done (express profile)", () => {
    renderStepper([
      station("discovery", "skipped"),
      station("g1", "skipped", "gate"),
      station("spec", "done"),
    ]);
    expect(stageItem("Shape")).toHaveClass("done");
  });

  it("adds the mini class when asked", () => {
    renderStepper([], true);
    expect(screen.getByRole("list")).toHaveClass("stepper", "mini");
  });

  it("has no mini class by default", () => {
    renderStepper([]);
    expect(screen.getByRole("list")).toHaveClass("stepper");
    expect(screen.getByRole("list")).not.toHaveClass("mini");
  });
});

describe("stageStates combinations", () => {
  it("stopped beats waiting and current in the same stage", () => {
    expect(
      stageStates([
        station("g5", "waiting", "gate"),
        station("g5", "current", "gate"),
        station("security", "stopped"),
      ])[2],
    ).toBe("stopped");
  });

  it("waiting beats current in the same stage", () => {
    expect(stageStates([station("g5", "waiting", "gate"), station("security", "current")])[2]).toBe(
      "waiting",
    );
  });

  it("a stage with some stations done and one todo is todo, not done", () => {
    const states = stageStates([station("plan", "done"), station("build", "todo")]);
    expect(states[2]).toBe("todo");
  });

  it("ignores stations with keys that belong to no stage", () => {
    expect(stageStates([station("bogus", "current")])).toEqual(["todo", "todo", "todo", "todo", "todo"]);
  });

  it("folds code review and security into Build, and delivery into Live", () => {
    const states = stageStates([station("security", "waiting"), station("delivery", "current")]);
    expect(states[2]).toBe("waiting");
    expect(states[4]).toBe("current");
  });

  it("folds architecture and G4 into Design", () => {
    const states = stageStates([station("architecture", "done", "gate"), station("g4", "current", "gate")]);
    expect(states[1]).toBe("current");
  });

  it("names each station's stage", () => {
    expect(STAGE_LABELS[stageOfStation("g2")]).toBe("Shape");
    expect(STAGE_LABELS[stageOfStation("g4")]).toBe("Design");
    expect(STAGE_LABELS[stageOfStation("g5")]).toBe("Build");
    expect(STAGE_LABELS[stageOfStation("g6")]).toBe("Ship");
    expect(STAGE_LABELS[stageOfStation("operate")]).toBe("Live");
    expect(stageOfStation("bogus")).toBe(-1);
  });
});

describe("currentStage combinations", () => {
  it("is the waiting stage when nothing is current", () => {
    expect(currentStage([station("release", "waiting")])).toBe(3);
  });

  it("is the stage after the last done stage", () => {
    expect(
      currentStage([
        station("discovery", "done"),
        station("spec", "done"),
        station("design", "done"),
        station("g4", "done", "gate"),
      ]),
    ).toBe(2);
  });

  it("never goes past Live", () => {
    expect(
      currentStage([
        station("discovery", "done"),
        station("spec", "done"),
        station("design", "done"),
        station("build", "done"),
        station("g5", "done", "gate"),
        station("release", "done"),
        station("operate", "done"),
      ]),
    ).toBe(4);
  });

  it("is 0 when the rail has only unknown stations", () => {
    expect(currentStage([station("bogus", "current")])).toBe(0);
  });
});
