import { useState } from "react";
import { http } from "../api";
import type { CrewRole, RosterNow, RosterPerson, RosterWeek, ShiftNo } from "../types";
import { useRemote } from "./admin/ui";

const ROLE: Record<CrewRole, string> = { RIDER: "Bike rider", DRIVER: "Ambulance driver", PARAMEDIC: "Paramedic" };
const dayText = (day: string, o: Intl.DateTimeFormatOptions) => new Date(`${day}T00:00:00Z`).toLocaleDateString("en-IN", { timeZone: "UTC", ...o });
const clock = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
/** "06:00-14:00" -> "06", the label on a shift button: its start hour (the legend above the grid gives the whole time). */
const short = (name: string) => name.slice(0, 5).replace(/:00$/, "");

type Keep = (r: { name: string; responder_code: string; operator: string; partner_name: string | null }) => boolean;
type Msg = { kind: "error" | "info"; text: string } | null;

/** The shift plan for one week, who is on shift now, and (for planners) a click on a shift to plan or remove it. */
export function Roster({ day, refresh, keep, canPlan }: { day: string; refresh: number; keep: Keep; canPlan: boolean }) {
  const week = useRemote<RosterWeek>(`/roster/week?day=${day}`, refresh);
  const now = useRemote<RosterNow>("/roster/now", refresh);
  const [busy, setBusy] = useState<string | null>(null);
  const [msg, setMsg] = useState<Msg>(null);

  const reload = () => { week.reload(); now.reload(); };
  const toggle = async (p: RosterWeek["people"][number], d: string, n: ShiftNo) => {
    const mine = p.plan[d] ?? [];
    const shifts = mine.includes(n) ? mine.filter((x) => x !== n) : [...mine, n].sort();
    setBusy(`${p.rider_id}:${d}`);
    try {
      const r = await http.put<{ warnings: string[] }>(`/roster/${d}/${p.rider_id}`, { shifts });
      setMsg(r.warnings.length ? { kind: "info", text: r.warnings.join(" ") } : null);
      reload();
    } catch (e) {
      setMsg({ kind: "error", text: (e as Error).message });
    } finally {
      setBusy(null);
    }
  };
  const copy = async () => {
    setBusy("copy");
    try {
      const r = await http.post<{ from: string; copied: number; skipped: number }>("/roster/copy-week", { day });
      const from = dayText(r.from, { day: "numeric", month: "short" });
      setMsg({ kind: "info", text: r.copied
        ? `Copied ${r.copied} shift${r.copied === 1 ? "" : "s"} from the week of ${from}.${r.skipped ? ` ${r.skipped} left out: the person already had a plan that day, or the shift is over.` : ""}`
        : `Nothing to copy from the week of ${from}${r.skipped ? ": everyone already has a plan on those days, or the shifts are over" : ""}.` });
      reload();
    } catch (e) {
      setMsg({ kind: "error", text: (e as Error).message });
    } finally {
      setBusy(null);
    }
  };

  const w = week.data;
  const people = (w?.people ?? []).filter(keep);
  const groups: [string, typeof people][] = [
    ["Bikes", people.filter((p) => p.responder_type === "BIKE")],
    ["Ambulances", people.filter((p) => p.responder_type === "AMBULANCE")],
  ];
  const cols = 3 + (w?.days.length ?? 7);
  return (
    <>
      {now.data && <OnShiftNow now={now.data} />}
      {now.error && <div className="login-msg error">{now.error}</div>}
      <div className="roster-head">
        <p className="muted small">
          {w ? <>Each day has three shifts, named by their start: {w.shifts.map((s) => `${short(s.name)} (${s.name})`).join(", ")}, India time, set on Admin &gt; Rules. A night shift counts for the day it starts.</> : "Loading…"}
          {canPlan && " Click a shift to plan it or take it off."}
        </p>
        {canPlan && <button onClick={copy} disabled={busy !== null}>Copy last week</button>}
      </div>
      {msg && <div className={`login-msg ${msg.kind}`} role="status">{msg.text}</div>}
      {week.error && <div className="login-msg error">{week.error}</div>}
      <div className="table-scroll">
        <table className="table roster">
          <thead>
            <tr>
              <th>Person</th><th>Vehicle</th>
              {w?.days.map((d) => (
                <th key={d} className={d === w.today ? "today" : ""}>{dayText(d, { weekday: "short", day: "numeric", month: "short" })}</th>
              ))}
              <th className="num">Shifts</th>
            </tr>
          </thead>
          <tbody>
            {w && groups.map(([label, list]) => list.length > 0 && [
              <tr key={label} className="group"><td colSpan={cols}>{label}</td></tr>,
              ...list.map((p) => (
                <tr key={p.rider_id}>
                  <td>
                    <b>{p.name}</b>
                    <div className="small muted">{ROLE[p.crew_role]}</div>
                    {!p.active && <span className="pill off">No longer works here</span>}
                    {p.active && p.missing_details.length > 0 && (
                      <span className="pill warnpill" title={`Cannot check in until the team enters: ${p.missing_details.join(", ")}`}>Details missing</span>
                    )}
                  </td>
                  <td>{p.responder_code}<div className="small muted">{p.area}</div></td>
                  {w.days.map((d) => (
                    <td key={d} className={`day${d === w.today ? " today" : ""}`}>
                      {w.shifts.map((s) => {
                        const on = (p.plan[d] ?? []).includes(s.n);
                        const over = w.over[d]?.includes(s.n);
                        return (
                          <button
                            key={s.n} className={`shift-btn${on ? " on" : ""}`} aria-pressed={on}
                            title={`${s.name}${on ? ": planned" : ""}${over ? " (over)" : ""}`}
                            aria-label={`${p.name}, ${dayText(d, { weekday: "long", day: "numeric", month: "long" })}, ${s.name}`}
                            disabled={!canPlan || over || busy !== null || (!on && !p.active)}
                            onClick={() => toggle(p, d, s.n)}
                          >{short(s.name)}</button>
                        );
                      })}
                    </td>
                  ))}
                  <td className="num">{Object.values(p.plan).reduce((n, s) => n + s.length, 0) || "–"}</td>
                </tr>
              )),
            ])}
            {w && !people.length && <tr><td colSpan={cols} className="muted">Nobody to plan. Add bike riders and ambulance crew on Admin &gt; Riders and crew.</td></tr>}
            {!w && !week.error && <tr><td colSpan={cols} className="muted">Loading…</td></tr>}
          </tbody>
          {w && people.length > 0 && (
            <tfoot>
              <Cover w={w} label="Bikes" value={(c) => c.bikes} />
              <Cover w={w} label="Ambulances" value={(c) => c.ambulances} />
              <Cover w={w} label={`Areas under ${w.min_bikes_per_area} bikes`} value={(c) => c.short.length} warn
                title={(c) => c.short.map((a) => `${a.area}: ${a.have} of ${a.need}`).join("\n")} />
            </tfoot>
          )}
        </table>
      </div>
    </>
  );
}

type CoverCell = RosterWeek["cover"][string][string];

/** One summary row under the grid: a number per day and shift, lined up with the shift buttons. */
function Cover({ w, label, value, warn, title }: {
  w: RosterWeek; label: string; value: (c: CoverCell) => number; warn?: boolean; title?: (c: CoverCell) => string;
}) {
  return (
    <tr className="cover">
      <td colSpan={2}>{label}</td>
      {w.days.map((d) => (
        <td key={d} className={`day${d === w.today ? " today" : ""}`}>
          {w.shifts.map((s) => {
            const c = w.cover[d][String(s.n)];
            const n = value(c);
            return <span key={s.n} className={`cover-n${warn && n ? " short" : ""}`} title={title?.(c) || `${s.name}: ${n}`}>{n}</span>;
          })}
        </td>
      ))}
      <td />
    </tr>
  );
}

const STATUS: Record<RosterNow["planned"][number]["status"], [string, string]> = {
  CHECKED_IN: ["on", "At work"], CHECKED_OUT: ["off", "Checked out"], LATE: ["expired", "Late"], DUE: ["off", "Not checked in yet"],
};

/** The shift running now: who is planned and whether they checked in, who checked in without a plan, and what comes next. */
function OnShiftNow({ now }: { now: RosterNow }) {
  const count = (s: string) => now.planned.filter((p) => p.status === s).length;
  const late = count("LATE");
  const who = (p: RosterPerson) => `${p.name} (${p.responder_code})`;
  return (
    <section className="card on-shift">
      <div className="on-shift-head">
        <h3>On shift now: {now.shift.name}</h3>
        <span className="small muted">{dayText(now.day, { weekday: "long", day: "numeric", month: "long" })}</span>
        <span className="small">
          {now.planned.length} planned · {count("CHECKED_IN")} at work
          {late > 0 && <> · <b className="late-n">{late} late</b></>}
          {count("CHECKED_OUT") > 0 && <> · {count("CHECKED_OUT")} checked out</>}
        </span>
      </div>
      {now.planned.length > 0 ? (
        <div className="on-shift-list">
          {now.planned.map((p) => {
            const [cls, text] = STATUS[p.status];
            return (
              <span key={p.rider_id} className="on-shift-person">
                {who(p)} <span className={`pill ${cls}`} title={p.status === "LATE" ? `Not checked in ${now.late_after_min} minutes after the start` : undefined}>
                  {text}{p.since && p.status !== "DUE" ? ` ${clock(p.since)}` : ""}
                </span>
              </span>
            );
          })}
        </div>
      ) : <p className="muted small">Nobody is planned for this shift.</p>}
      {now.unplanned.length > 0 && (
        <p className="small">At work without a plan for this shift: {now.unplanned.map((p) => `${who(p)} since ${clock(p.since)}`).join(", ")}.</p>
      )}
      <p className="small muted">
        Next: {now.next.shift.name} from {clock(now.next.starts)}, {now.next.planned.length ? `${now.next.planned.length} planned (${now.next.planned.map((p) => p.name).join(", ")})` : "nobody planned yet"}.
      </p>
    </section>
  );
}
