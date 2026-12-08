import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TriagePanel } from "./Decision";

describe("TriagePanel", () => {
  it("shows the likely cause, its confidence and the evidence", () => {
    render(
      <TriagePanel
        triage={{
          cause: "design",
          confidence: "medium",
          evidence: ["AC-2 fails where o/api, o/web meet"],
          repos: ["o/api", "o/web"],
          route: "people",
        }}
      />,
    );
    expect(screen.getByText(/the parts don't fit together/)).toBeTruthy();
    expect(screen.getByText(/medium confidence/)).toBeTruthy();
    expect(screen.getByText(/o\/api, o\/web meet/)).toBeTruthy();
  });
});
