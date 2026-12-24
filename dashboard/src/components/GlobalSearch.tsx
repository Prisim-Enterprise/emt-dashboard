import { useEffect, useMemo, useRef, useState } from "react";
import { can } from "../auth";
import { EMERGENCY_LABEL, STATUS_LABEL } from "../format";
import { href } from "../router";
import type { Me } from "../types";
import type { Live } from "../useLive";
import { Icon, type IconName } from "./icons";

/** One box to find a request, a vehicle or a hospital from what is already loaded (nothing is sent to the server while
 *  typing), and a way on to the patient search. Ctrl K (or ⌘K) puts the cursor in it. */
interface Hit { key: string; icon: IconName; title: string; sub: string; go: () => void }

export const PATIENT_SEARCH_KEY = "emt.patientSearch";

export function GlobalSearch({ user, live, onOpenCase }: { user: Me; live: Live; onOpenCase: (id: number) => void }) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); input.current?.focus(); setOpen(true); }
    };
    const onDown = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onDown);
    return () => { window.removeEventListener("keydown", onKey); document.removeEventListener("mousedown", onDown); };
  }, []);

  const hits = useMemo<Hit[]>(() => {
    const t = q.trim().toLowerCase();
    if (t.length < 2) return [];
    const digits = t.replace(/\D/g, "");
    const has = (...xs: (string | null | undefined)[]) => xs.some((x) => x && x.toLowerCase().includes(t));
    const out: Hit[] = [];
    const cases = [...live.cases.values(), ...live.cancelled.values()];
    for (const c of cases) {
      const phone = (c.caller_phone ?? "").replace(/\D/g, "");
      const kind = c.emergency_type ? EMERGENCY_LABEL[c.emergency_type] : null;
      if (has(c.code, c.area, c.caller_name, c.patient_name, kind, c.description) || (digits.length >= 4 && phone.includes(digits))) {
        out.push({ key: `c${c.id}`, icon: "sos", title: `${c.code}${kind ? ` · ${kind}` : ""}`, sub: `${STATUS_LABEL[c.status]}${c.area ? ` · ${c.area}` : ""}`, go: () => onOpenCase(c.id) });
      }
    }
    for (const r of live.responders.values()) {
      if (has(r.code, r.registration_no, r.crew_name, r.area)) {
        out.push({
          key: `r${r.id}`, icon: r.type === "BIKE" ? "bike" : "ambulance", title: r.code,
          sub: `${r.type === "BIKE" ? "Bike" : "Ambulance"} · ${r.status === "AVAILABLE" ? "free" : r.status === "BUSY" ? `on ${r.case_code ?? "a case"}` : "offline"} · ${r.area}`,
          go: () => (r.current_case_id ? onOpenCase(r.current_case_id) : (window.location.hash = href("ops", "map"))),
        });
      }
    }
    for (const h of live.hospitals) {
      if (has(h.name)) {
        out.push({ key: `h${h.id}`, icon: "hospital", title: h.name, sub: `Hospital · ${h.beds_available ?? 0} beds free`,
          go: () => { window.location.hash = can(user, "master.manage") ? href("admin", "hospitals") : href("ops", "map"); } });
      }
    }
    const list = out.slice(0, 8);
    if (can(user, "patients.view")) {
      list.push({ key: "p", icon: "users", title: `Search patients for "${q.trim()}"`, sub: "Family profiles from the user app",
        go: () => { try { sessionStorage.setItem(PATIENT_SEARCH_KEY, q.trim()); } catch { /* the patients page opens without it */ } window.location.hash = href("patients"); } });
    }
    return list;
  }, [q, live.cases, live.cancelled, live.responders, live.hospitals, user, onOpenCase]);

  useEffect(() => setAt(0), [q]);
  const choose = (h: Hit) => { h.go(); setOpen(false); setQ(""); input.current?.blur(); };

  return (
    <div className="gsearch" ref={box}>
      <Icon name="search" size={17} />
      <input
        ref={input} value={q} placeholder="Search cases, patients, vehicles, hospitals…" aria-label="Search"
        onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Escape") { setOpen(false); input.current?.blur(); }
          else if (e.key === "ArrowDown") { e.preventDefault(); setAt((i) => Math.min(i + 1, hits.length - 1)); }
          else if (e.key === "ArrowUp") { e.preventDefault(); setAt((i) => Math.max(i - 1, 0)); }
          else if (e.key === "Enter" && hits[at]) choose(hits[at]);
        }}
      />
      <kbd>Ctrl K</kbd>
      {open && q.trim().length >= 2 && (
        <div className="gsearch-menu" role="listbox">
          {hits.map((h, i) => (
            <button key={h.key} role="option" aria-selected={i === at} className={i === at ? "on" : ""} onMouseEnter={() => setAt(i)} onClick={() => choose(h)}>
              <Icon name={h.icon} size={17} />
              <span><b>{h.title}</b><small>{h.sub}</small></span>
            </button>
          ))}
          {hits.length === 0 && <p className="muted small">Nothing found for "{q.trim()}".</p>}
        </div>
      )}
    </div>
  );
}
