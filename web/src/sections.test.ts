import { describe, expect, it } from "vitest";
import { SECTIONS, sectionOf, tabsFor } from "./sections";

describe("sections", () => {
  it.each([
    ["/today", "home"],
    ["/inbox", "decisions"],
    ["/reviews/r1", "decisions"],
    ["/board", "projects"],
    ["/features/FARM-FEAT-1", "projects"],
    ["/products/CLN", "projects"],
    ["/initiatives/i1", "projects"],
    ["/releases/r1", "projects"],
    ["/incidents/FARM-INC-1", "operate"],
    ["/support", "operate"],
    ["/workspaces/acme", "settings"],
    ["/join/acme/token", "settings"],
    ["/start", "settings"],
  ])("puts %s in %s", (path, id) => {
    expect(sectionOf(path)?.id).toBe(id);
  });

  it("leaves New request and More outside every section", () => {
    expect(sectionOf("/intake")).toBeNull();
    expect(sectionOf("/intake/s1")).toBeNull();
    expect(sectionOf("/more")).toBeNull();
  });

  it("doesn't match a prefix that is only part of a word", () => {
    expect(sectionOf("/costsheet")).toBeNull();
  });

  it("shows tabs on a section's list pages only", () => {
    expect(tabsFor("/costs")?.id).toBe("operate");
    expect(tabsFor("/incidents/FARM-INC-1")).toBeNull();
    expect(tabsFor("/today")).toBeNull();
    expect(tabsFor("/inbox")).toBeNull();
  });

  it("gives every page one section", () => {
    const all = SECTIONS.flatMap((s) => s.pages.map((p) => p.to));
    expect(new Set(all).size).toBe(all.length);
  });
});
