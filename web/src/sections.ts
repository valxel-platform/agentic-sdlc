// The five sections of the app and the pages in each. The rail, the section tabs at the top of a
// page, the phone's More screen and the ⌘K palette all read this list, so a page has one name and
// one place everywhere. Pages keep their own URLs; a section is a way to find them.

export type SubPage = { label: string; to: string };

export type Section = {
  id: "home" | "decisions" | "projects" | "operate" | "settings";
  label: string;
  /** Where the section's own link goes: its first page. */
  to: string;
  /** Pages listed under the section in the rail and as tabs on those pages. */
  pages: SubPage[];
  /** Other path prefixes that belong to the section (detail pages, aliases). */
  also: string[];
};

export const SECTIONS: Section[] = [
  { id: "home", label: "Home", to: "/today", pages: [], also: ["/today"] },
  {
    id: "decisions",
    label: "Decisions",
    to: "/inbox",
    pages: [],
    also: ["/inbox", "/reviews", "/decisions"],
  },
  {
    id: "projects",
    label: "Projects",
    to: "/board",
    pages: [
      { label: "Features", to: "/board" },
      { label: "Products", to: "/products" },
      { label: "Roadmap", to: "/roadmap" },
      { label: "Programs", to: "/programs" },
      { label: "Estate mappings", to: "/mappings" },
      { label: "Connections", to: "/connections" },
    ],
    also: ["/features", "/initiatives", "/releases", "/projects"],
  },
  {
    id: "operate",
    label: "Operate",
    to: "/incidents",
    pages: [
      { label: "Incidents", to: "/incidents" },
      { label: "Changes", to: "/changes" },
      { label: "Costs", to: "/costs" },
      { label: "Agent health", to: "/health" },
      { label: "Inventory", to: "/inventory" },
      { label: "Lessons", to: "/lessons" },
      { label: "Pilot", to: "/pilot" },
      { label: "Support", to: "/support" },
    ],
    also: ["/operate"],
  },
  {
    id: "settings",
    label: "Settings",
    to: "/workspaces",
    pages: [
      { label: "Workspace", to: "/workspaces" },
      { label: "Connected apps", to: "/connected-apps" },
      { label: "Activity", to: "/activity" },
      { label: "New workspace", to: "/start" },
    ],
    also: ["/join", "/settings"],
  },
];

/** Section aliases, so /operate or /settings in a link or a bookmark lands on the first page. */
export const SECTION_ALIASES: [string, string][] = [
  ["/decisions", "/inbox"],
  ["/projects", "/board"],
  ["/operate", "/incidents"],
  ["/settings", "/workspaces"],
];

function under(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(prefix + "/");
}

/** The section a path belongs to, or null for pages outside every section (New request, More). */
export function sectionOf(path: string): Section | null {
  return (
    SECTIONS.find((s) => s.pages.some((p) => under(path, p.to)) || s.also.some((a) => under(path, a))) ?? null
  );
}

/** The section whose tabs to show at the top of a page: only on a section's list pages, not on a
 * detail page (a feature, an incident), which has its own way back. */
export function tabsFor(path: string): Section | null {
  const s = sectionOf(path);
  return s && s.pages.some((p) => p.to === path) ? s : null;
}
