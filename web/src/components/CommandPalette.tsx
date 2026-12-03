import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, type FeatureSummary, type Me, type PendingItem } from "../api";
import { threadPath } from "../vocab";
import { SECTIONS } from "../sections";

type Entry = { label: string; hint?: string; to: string; group: string };

// Every section, then every page in one, named as the rail names them (see sections.ts).
const GO_TO: Entry[] = [
  ...SECTIONS.filter((s) => s.pages.length === 0).map((s) => ({ label: s.label, to: s.to, group: "Go to" })),
  ...SECTIONS.flatMap((s) =>
    s.pages.map((p) => ({ label: p.label, hint: s.label, to: p.to, group: "Go to" })),
  ),
  { label: "Start a new product", to: "/products", group: "Actions" },
  { label: "Start a new request", to: "/intake", group: "Actions" },
];

/**
 * ⌘K / Ctrl+K palette. Client-side only: entries come from the fixed route
 * list plus already-fetched features and pending decisions — no search endpoint.
 */
export function CommandPalette({ open, onClose, me }: { open: boolean; onClose: () => void; me: Me }) {
  const nav = useNavigate();
  const [q, setQ] = useState("");
  const [sel, setSel] = useState(0);
  const [features, setFeatures] = useState<FeatureSummary[]>([]);
  const [pending, setPending] = useState<PendingItem[]>([]);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQ("");
    setSel(0);
    input.current?.focus();
    api
      .features()
      .then(setFeatures)
      .catch(() => {});
    api
      .inbox(true)
      .then(setPending)
      .catch(() => {});
  }, [open]);

  const entries = useMemo<Entry[]>(() => {
    const all: Entry[] = [...GO_TO];
    for (const f of features) {
      all.push({ label: f.title, hint: f.feature_id, to: `/features/${f.feature_id}`, group: "Features" });
    }
    for (const p of pending) {
      all.push({
        label: p.title ?? p.feature_id ?? "Decision",
        hint: p.feature_id,
        to: p.feature_id ? threadPath(p.feature_id) : "/inbox",
        group: "Decisions",
      });
    }
    for (const l of me.lanes) {
      all.push({ label: l.name, hint: l.id, to: "/products", group: "Products" });
    }
    return all;
  }, [features, pending, me.lanes]);

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle) return entries;
    return entries.filter((e) => `${e.label} ${e.hint ?? ""}`.toLowerCase().includes(needle));
  }, [entries, q]);

  useEffect(() => {
    setSel(0);
  }, [q]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setSel((s) => Math.min(filtered.length - 1, s + 1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setSel((s) => Math.max(0, s - 1));
      } else if (e.key === "Enter" && filtered[sel]) {
        e.preventDefault();
        nav(filtered[sel].to);
        onClose();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, filtered, sel, nav, onClose]);

  if (!open) return null;
  let lastGroup = "";
  return (
    <div className="palette-overlay" onClick={onClose} role="dialog" aria-label="Search and go to">
      <div className="palette" onClick={(e) => e.stopPropagation()}>
        <input
          ref={input}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="Search projects, approvals, apps…"
          aria-label="Search projects, approvals, apps"
          autoFocus
        />
        <div className="palette-list" role="listbox" aria-label="Results">
          {filtered.length === 0 && <p className="palette-empty">Nothing matches “{q}”.</p>}
          {filtered.map((e, i) => {
            const head = e.group !== lastGroup ? <div className="palette-group">{e.group}</div> : null;
            lastGroup = e.group;
            return (
              <div key={`${e.group}-${e.label}-${e.hint ?? ""}-${i}`}>
                {head}
                <button
                  type="button"
                  role="option"
                  aria-selected={i === sel}
                  className={i === sel ? "sel" : ""}
                  onMouseEnter={() => setSel(i)}
                  onClick={() => {
                    nav(e.to);
                    onClose();
                  }}
                >
                  <span>{e.label}</span>
                  {e.hint && <span className="hint">{e.hint}</span>}
                </button>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
