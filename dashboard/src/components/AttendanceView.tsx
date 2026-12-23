import { useEffect, useState } from "react";
import { blobUrl, http } from "../api";
import { can } from "../auth";
import { actorLabel } from "../format";
import type { AttendanceRecord, AttendanceSide, AttendanceWeek, CrewRole, DutyRecord, Me, PayBonus, PayRate, PayWeek } from "../types";
import { Field, FormErrors, Modal, matches, useHiddenErrors, useRemote, useSubmit } from "./admin/ui";
import { Roster } from "./RosterView";
import { istTime } from "./ReportsView";

const ROLE: Record<CrewRole, string> = { RIDER: "Bike rider", DRIVER: "Ambulance driver", PARAMEDIC: "Paramedic" };
const FLAG: Record<string, string> = {
  FAR_IN: "Checked in far from area", FAR_OUT: "Checked out far from area",
  NO_LOCATION_IN: "No location at check-in", NO_LOCATION_OUT: "No location at check-out", NO_CHECK_OUT: "No check-out",
};

const todayIst = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
/** Dates without a time: kept in UTC so that no time zone can move them to another day. */
const addDays = (day: string, n: number) => new Date(Date.parse(`${day}T00:00:00Z`) + n * 86_400_000).toISOString().slice(0, 10);
const dayText = (day: string, o: Intl.DateTimeFormatOptions) => new Date(`${day}T00:00:00Z`).toLocaleDateString("en-IN", { timeZone: "UTC", ...o });
const clock = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });

type Who = { operator: string; partner_name: string | null };
const isOwn = (r: Who) => r.operator === "OWN";
const fleetText = (r: Who) => (isOwn(r) ? "Own" : r.partner_name ?? "Partner");

/** Who worked, where they checked in and out, the weekly totals that pay is based on, and the shift roster.
 * Someone who may see the roster but not attendance (dispatch) gets the roster only. */
export function AttendanceView({ user, refresh }: { user: Me; refresh: number }) {
  const records = can(user, "attendance.view");
  const [tab, setTab] = useState<"day" | "shifts" | "week" | "pay" | "roster">(records ? "day" : "roster");
  const [day, setDay] = useState(todayIst);
  const [fleet, setFleet] = useState<"" | "own" | "partner">("");
  const [search, setSearch] = useState("");
  const byDay = tab === "day" || tab === "shifts";
  const step = byDay ? 1 : 7;
  const keep = (r: Who & { name: string; responder_code: string }) =>
    (!fleet || isOwn(r) === (fleet === "own")) && [r.name, r.responder_code, r.partner_name ?? ""].some((t) => matches(t, search));
  return (
    <div className="page">
      <div className="page-head"><h2>{records ? "Attendance" : "Roster"}</h2></div>
      <div className="toolbar">
        {records && <>
          <button className={tab === "day" ? "primary" : ""} aria-pressed={tab === "day"} onClick={() => setTab("day")}>Day</button>
          <button className={tab === "shifts" ? "primary" : ""} aria-pressed={tab === "shifts"} onClick={() => setTab("shifts")}>Shifts</button>
          <button className={tab === "week" ? "primary" : ""} aria-pressed={tab === "week"} onClick={() => setTab("week")}>Week</button>
        </>}
        {can(user, "roster.view") && records && <button className={tab === "roster" ? "primary" : ""} aria-pressed={tab === "roster"} onClick={() => setTab("roster")}>Roster</button>}
        {can(user, "pay.manage") && <button className={tab === "pay" ? "primary" : ""} aria-pressed={tab === "pay"} onClick={() => setTab("pay")}>Pay</button>}
        <button onClick={() => setDay(addDays(day, -step))} aria-label={byDay ? "Previous day" : "Previous week"}>‹</button>
        <input type="date" value={day} onChange={(e) => e.target.value && setDay(e.target.value)} aria-label="Date" />
        <button onClick={() => setDay(addDays(day, step))} aria-label={byDay ? "Next day" : "Next week"}>›</button>
        {tab !== "shifts" && (
          <select value={fleet} onChange={(e) => setFleet(e.target.value as typeof fleet)} aria-label="Fleet">
            <option value="">Own and partner fleet</option>
            <option value="own">Own fleet</option>
            <option value="partner">Partner fleet</option>
          </select>
        )}
        <input className="search" type="search" placeholder="Search name, vehicle or partner…" value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search" />
      </div>
      {tab === "day" && <Day key={day} day={day} refresh={refresh} keep={keep} canReview={can(user, "attendance.review")} />}
      {tab === "shifts" && <Shifts key={day} day={day} refresh={refresh} search={search} />}
      {tab === "week" && <Week key={day} day={day} refresh={refresh} keep={keep} onDay={(d) => { setDay(d); setTab("day"); }} />}
      {tab === "pay" && <Pay key={day} day={day} refresh={refresh} keep={keep} />}
      {tab === "roster" && <Roster key={day} day={day} refresh={refresh} keep={keep} canPlan={can(user, "roster.manage")} />}
    </div>
  );
}

type Keep = (r: Who & { name: string; responder_code: string }) => boolean;

function Day({ day, refresh, keep, canReview }: { day: string; refresh: number; keep: Keep; canReview: boolean }) {
  const list = useRemote<AttendanceRecord[]>(`/attendance?day=${day}`, refresh);
  const [openId, setOpenId] = useState<number | null>(null);
  const shown = (list.data ?? []).filter(keep);
  const open = list.data?.find((r) => r.id === openId);
  return (
    <>
      {list.error && <div className="login-msg error">{list.error}</div>}
      <div className="table-scroll">
        <table className="table">
          <thead><tr><th>Name</th><th>Role</th><th>Vehicle</th><th>Fleet</th><th>In</th><th>Out</th><th>Hours</th><th>Check</th><th /></tr></thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id}>
                <td><b>{r.name}</b></td>
                <td>{ROLE[r.crew_role]}</td>
                <td>{r.responder_code}</td>
                <td>{fleetText(r)}</td>
                <td className="num">{clock(r.check_in.at)}</td>
                <td className="num">{r.check_out ? clock(r.check_out.at) : r.open ? "At work" : "–"}</td>
                <td className="num">{r.hours ?? "–"}</td>
                <td className="small"><Check r={r} /></td>
                <td className="row-actions"><button onClick={() => setOpenId(r.id)}>{canReview && r.needs_review ? "Review" : "Open"}</button></td>
              </tr>
            ))}
            {list.data && !shown.length && <tr><td colSpan={9} className="muted">Nobody checked in on {dayText(day, { day: "numeric", month: "long" })}.</td></tr>}
            {!list.data && !list.error && <tr><td colSpan={9} className="muted">Loading…</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="muted small">Times are India time. A night shift counts for the day it started.</p>
      {open && <RecordDialog r={open} canReview={canReview} onClose={() => setOpenId(null)} onSaved={() => { setOpenId(null); list.reload(); }} />}
    </>
  );
}

const ENDED: Record<string, string> = {
  SET_OFFLINE_BY_STAFF: "Set offline from the dashboard", VEHICLE_DEACTIVATED: "Vehicle deactivated",
  APP_DISCONNECTED: "App disconnected by an admin", VEHICLE_NOT_READY: "Vehicle check failed",
};

/** Where the phone was, as a link to the map, and how far that is from the centre of the vehicle's area. */
function Place({ at }: { at: AttendanceSide }) {
  if (at.lat === null || at.lng === null) return <span className="muted">No location</span>;
  return (
    <a href={`https://www.google.com/maps?q=${at.lat},${at.lng}`} target="_blank" rel="noreferrer">
      {at.distance_km === null ? "Map" : `${at.distance_km} km from area`}
    </a>
  );
}

/** Each time a bike or ambulance went online that day: when and where, when and where it ended, and the crew's note. */
function Shifts({ day, refresh, search }: { day: string; refresh: number; search: string }) {
  const list = useRemote<DutyRecord[]>(`/duty?day=${day}`, refresh);
  const shown = (list.data ?? []).filter((r) => [r.responder_code, r.person ?? "", r.area, r.note ?? ""].some((t) => matches(t, search)));
  return (
    <>
      {list.error && <div className="login-msg error">{list.error}</div>}
      <div className="table-scroll">
        <table className="table">
          <thead><tr><th>Vehicle</th><th>Who</th><th>Area</th><th>Online</th><th>Where</th><th>Offline</th><th>Where</th><th>Hours</th><th>Note</th></tr></thead>
          <tbody>
            {shown.map((r) => (
              <tr key={r.id}>
                <td><b>{r.responder_code}</b></td>
                <td>{r.person ? `${r.person}${r.crew_role ? `, ${ROLE[r.crew_role]}` : ""}` : actorLabel(r.start.by)}</td>
                <td>{r.area}</td>
                <td className="num">{r.day === day ? clock(r.start.at) : `${dayText(r.day, { day: "numeric", month: "short" })}, ${clock(r.start.at)}`}</td>
                <td className="small"><Place at={r.start} /></td>
                <td className="num">{r.end ? clock(r.end.at) : "Online now"}</td>
                <td className="small">{r.end && (r.end_reason === "ENDED_BY_CREW" ? <Place at={r.end} /> : <span className="muted">–</span>)}</td>
                <td className="num">{r.hours}</td>
                <td className="small">{r.note ?? (r.end_reason ? <span className="muted">{ENDED[r.end_reason] ?? r.end_reason}</span> : "")}</td>
              </tr>
            ))}
            {list.data && !shown.length && <tr><td colSpan={9} className="muted">No vehicle went online on {dayText(day, { day: "numeric", month: "long" })}.</td></tr>}
            {!list.data && !list.error && <tr><td colSpan={9} className="muted">Loading…</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="muted small">
        A shift starts when the crew go online in their app and ends when they go offline, which needs a note from them.
        Times are India time. A shift counts for the day it started.
      </p>
    </>
  );
}

function Check({ r }: { r: AttendanceRecord }) {
  if (r.review === "REJECTED") return <span title={r.review_note ?? ""}>Rejected</span>;
  if (r.review === "APPROVED") return <>Approved</>;
  if (!r.flags.length) return <span className="muted">OK</span>;
  return <>{r.flags.map((f) => <span key={f} className="pill warnpill">{FLAG[f] ?? f}</span>)}</>;
}

function RecordDialog({ r, canReview, onClose, onSaved }: { r: AttendanceRecord; canReview: boolean; onClose: () => void; onSaved: () => void }) {
  const [note, setNote] = useState(r.review_note ?? "");
  const s = useSubmit();
  const { ref, hidden } = useHiddenErrors<HTMLDivElement>(s);
  const decide = async (decision: "APPROVED" | "REJECTED") => {
    if (await s.run(() => http.post(`/attendance/${r.id}/review`, { decision, note: note.trim() || null }))) onSaved();
  };
  return (
    <Modal title={`${r.name}, ${dayText(r.day, { day: "numeric", month: "long" })}`} onClose={onClose} wide>
      <div className="form" ref={ref}>
        <div className="small">{ROLE[r.crew_role]} on {r.responder_code} · {fleetText(r)} · Area: {r.area}</div>
        <div className="two">
          <Side id={r.id} side="in" title="Check-in" at={r.check_in} area={r.area} />
          {r.check_out
            ? <Side id={r.id} side="out" title="Check-out" at={r.check_out} area={r.area} />
            : <div><b>Check-out</b><p className="muted">{r.open ? "Still at work" : "Never checked out, so no hours are counted."}</p></div>}
        </div>
        {r.flags.length > 0 && <div>{r.flags.map((f) => <span key={f} className="pill warnpill">{FLAG[f] ?? f}</span>)}</div>}
        {r.review && r.reviewed_at && (
          <div className="small">{r.review === "APPROVED" ? "Approved" : "Rejected"} by {actorLabel(r.reviewed_by ?? "")}, {istTime(r.reviewed_at)}</div>
        )}
        {canReview ? (
          <>
            <Field label="Note" hint={`Needed to reject. ${r.name} sees it in their app.`}>
              <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={300} />
            </Field>
            <FormErrors submit={s} hidden={hidden} />
            <div className="actions">
              <button className="danger" disabled={s.busy || !note.trim()} onClick={() => decide("REJECTED")}>Reject</button>
              <button className="primary" disabled={s.busy} onClick={() => decide("APPROVED")}>Approve</button>
            </div>
          </>
        ) : r.review_note && <div className="small">Note: {r.review_note}</div>}
      </div>
    </Modal>
  );
}

function Side({ id, side, title, at, area }: { id: number; side: "in" | "out"; title: string; at: AttendanceSide; area: string }) {
  return (
    <div>
      <b>{title}</b> {istTime(at.at)}
      <Photo path={`/attendance/${id}/photo/${side}`} alt={`${title} photo`} />
      <div className="small">
        {at.lat === null || at.lng === null ? "No location was sent" : (
          <>
            {at.distance_km} km from {area}{at.accuracy_m !== null && ` (within ${Math.round(at.accuracy_m)} m)`} ·{" "}
            <a href={`https://www.openstreetmap.org/?mlat=${at.lat}&mlon=${at.lng}#map=16/${at.lat}/${at.lng}`} target="_blank" rel="noreferrer">Map</a>
          </>
        )}
      </div>
    </div>
  );
}

function Photo({ path, alt }: { path: string; alt: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let made: string | null = null;
    let live = true;
    blobUrl(path)
      .then((u) => { made = u; if (live) setUrl(u); else URL.revokeObjectURL(u); })
      .catch(() => live && setFailed(true));
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [path]);
  if (failed) return <p className="muted small">Photo unavailable</p>;
  if (!url) return <p className="muted small">Loading photo…</p>;
  return <img src={url} alt={alt} className="attendance-photo" />;
}

function Week({ day, refresh, keep, onDay }: { day: string; refresh: number; keep: Keep; onDay: (day: string) => void }) {
  const week = useRemote<AttendanceWeek>(`/attendance/week?day=${day}`, refresh);
  if (week.error) return <div className="login-msg error">{week.error}</div>;
  if (!week.data) return <p className="muted">Loading…</p>;
  const { days, people } = week.data;
  const shown = people.filter(keep);
  return (
    <>
      <b>{weekText(days[0], days[6])}</b>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Name</th><th>Role</th><th>Vehicle</th><th>Fleet</th>
              {days.map((d) => <th key={d}><button className="link" onClick={() => onDay(d)}>{dayText(d, { weekday: "short", day: "numeric" })}</button></th>)}
              <th>Days</th><th>Hours</th><th>To review</th><th>Rejected</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => (
              <tr key={p.rider_id} className={p.active ? "" : "inactive"}>
                <td><b>{p.name}</b></td>
                <td>{ROLE[p.crew_role]}</td>
                <td>{p.responder_code}</td>
                <td>{fleetText(p)}</td>
                {days.map((d) => <td key={d}>{p.days.includes(d) ? <span aria-label="Present">✓</span> : <span className="muted" aria-label="No attendance">·</span>}</td>)}
                <td className="num"><b>{p.days_present}</b></td>
                <td className="num">{p.hours.toFixed(1)}</td>
                <td className="num">{p.to_review > 0 ? <span className="pill warnpill">{p.to_review}</span> : 0}</td>
                <td className="num">{p.rejected}</td>
              </tr>
            ))}
            {!shown.length && <tr><td colSpan={15} className="muted">Nothing to show.</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="muted small">Rejected records are not counted. A day without a check-out counts as present, with no hours.</p>
    </>
  );
}

const rupees = (n: number) => `₹${n.toLocaleString("en-IN")}`;
const weekText = (from: string, to: string) =>
  `${dayText(from, { day: "numeric", month: "short" })} to ${dayText(to, { day: "numeric", month: "short", year: "numeric" })}`;

/** Days present times the daily rate of the role, plus the bonus for a good average rating. */
function Pay({ day, refresh, keep }: { day: string; refresh: number; keep: Keep }) {
  const week = useRemote<PayWeek>(`/pay/week?day=${day}`, refresh);
  const rates = useRemote<PayRate[]>("/pay/rates");
  const bonuses = useRemote<PayBonus[]>("/pay/bonus");
  const failed = week.error ?? rates.error ?? bonuses.error;
  if (failed) return <div className="login-msg error">{failed}</div>;
  if (!week.data || !rates.data || !bonuses.data) return <p className="muted">Loading…</p>;
  const w = week.data;
  const shown = w.people.filter(keep);
  const total = shown.reduce((sum, p) => sum + (p.pay_inr ?? 0), 0);
  const toReview = shown.reduce((sum, p) => sum + p.to_review, 0);
  return (
    <>
      <b>{weekText(w.from, w.to)}</b>
      {w.missing_rates.length > 0 && (
        <div className="banner warn" role="status">Set a daily rate that covers this week for: {w.missing_rates.map((r) => ROLE[r]).join(", ")}. Until then those people are not in the total.</div>
      )}
      {w.bonus_inr === null && shown.some((p) => p.bonus_earned) && (
        <div className="banner warn" role="status">Someone earned the rating bonus, but no amount is set for this week. Set it below.</div>
      )}
      {!w.ended && <div className="banner warn" role="status">This week has not ended, so the amounts can still change.</div>}
      {toReview > 0 && <div className="banner warn" role="status">{toReview} attendance {toReview === 1 ? "record is" : "records are"} waiting for review. They are counted as present until someone rejects them.</div>}
      <div className="table-scroll">
        <table className="table">
          <thead><tr><th>Name</th><th>Vehicle</th><th>Fleet</th><th>Role and daily rate</th><th>Days</th><th>To review</th><th>Rating</th><th>Bonus</th><th>Pay</th></tr></thead>
          <tbody>
            {shown.map((p) => (
              <tr key={p.rider_id} className={p.active ? "" : "inactive"}>
                <td><b>{p.name}</b></td>
                <td>{p.responder_code}</td>
                <td>{fleetText(p)}</td>
                <td>
                  {p.lines.length === 0 && ROLE[p.crew_role]}
                  {p.lines.map((l) => (
                    <div key={`${l.crew_role}-${l.rate_inr}`}>
                      {ROLE[l.crew_role]}, {l.rate_inr === null ? "no rate set" : rupees(l.rate_inr)}{p.lines.length > 1 && ` × ${l.days}`}
                    </div>
                  ))}
                </td>
                <td className="num">{p.days_present}</td>
                <td className="num">{p.to_review > 0 ? <span className="pill warnpill">{p.to_review}</span> : 0}</td>
                <td className="num">{p.rating === null ? <span className="muted">No ratings</span> : `${p.rating.toFixed(2)} of 5 (${p.rated_cases} ${p.rated_cases === 1 ? "case" : "cases"})`}</td>
                <td className="num">{p.bonus_earned ? (w.bonus_inr === null ? "Not set" : rupees(p.bonus_inr)) : <span className="muted">–</span>}</td>
                <td className="num"><b>{p.pay_inr === null ? "–" : rupees(p.pay_inr)}</b></td>
              </tr>
            ))}
            {shown.length > 0 && <tr><td colSpan={8}><b>Total</b></td><td className="num"><b>{rupees(total)}</b></td></tr>}
            {!shown.length && <tr><td colSpan={9} className="muted">Nothing to show.</td></tr>}
          </tbody>
        </table>
      </div>
      <p className="muted small">Pay is days present × the daily rate, plus the bonus for an average rating of {w.bonus_min_rating} or more. The rating is the average callers gave the cases taken while the person was checked in.</p>
      <section className="card">
        <h3>Daily rates</h3>
        <table className="table narrow">
          <thead><tr><th>Role</th><th>Rates so far</th><th>New rate (₹ per day)</th><th>From</th><th /></tr></thead>
          <tbody>
            {(Object.keys(ROLE) as CrewRole[]).map((r) => (
              <RateRow key={r} role={r} rates={rates.data!.filter((x) => x.crew_role === r)} monday={w.from} onSaved={() => { rates.reload(); week.reload(); }} />
            ))}
          </tbody>
        </table>
        <p className="muted small">A new rate counts from its start date. Days before it keep the rate they had.</p>
      </section>
      <section className="card">
        <h3>Rating bonus</h3>
        <p className="muted small">Paid once a week to everyone whose average rating that week is {w.bonus_min_rating} or more. Someone without ratings gets none. Set 0 to stop it.</p>
        <table className="table narrow">
          <thead><tr><th>Bonuses so far</th><th>New bonus (₹ per week)</th><th>From the week of</th><th /></tr></thead>
          <tbody><BonusRow bonuses={bonuses.data} monday={w.from} onSaved={() => { bonuses.reload(); week.reload(); }} /></tbody>
        </table>
      </section>
    </>
  );
}

function RateRow({ role, rates, monday, onSaved }: { role: CrewRole; rates: PayRate[]; monday: string; onSaved: () => void }) {
  const [rate, setRate] = useState("");
  // The first rate covers the week on screen; a later one starts today unless another date is chosen.
  const [from, setFrom] = useState(rates.length ? todayIst() : monday);
  const s = useSubmit(["from_day", "rate_inr"]);
  const { ref, hidden } = useHiddenErrors<HTMLTableRowElement>(s);
  const save = async () => {
    if (await s.run(() => http.put(`/pay/rates/${role}`, { rate_inr: Number(rate), from_day: from }))) { setRate(""); onSaved(); }
  };
  return (
    <tr ref={ref}>
      <td>{ROLE[role]}</td>
      <td className="small">
        {rates.length === 0 && <span className="muted">None yet</span>}
        {rates.slice(0, 3).map((r) => <div key={r.from_day}>{rupees(r.rate_inr)} from {dayText(r.from_day, { day: "numeric", month: "short", year: "numeric" })}</div>)}
      </td>
      <td>
        <input type="number" min={1} step={1} value={rate} onChange={(e) => setRate(e.target.value)} aria-label={`${ROLE[role]} daily rate`} />
        {s.fields.rate_inr && <span className="field-error" role="alert">{s.fields.rate_inr}</span>}
      </td>
      <td>
        <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label={`${ROLE[role]} rate starts`} />
        {s.fields.from_day && <span className="field-error" role="alert">{s.fields.from_day}</span>}
      </td>
      <td className="row-actions">
        <button className="primary" disabled={s.busy || !rate || !from} onClick={save}>Save</button>
        {[s.error, ...hidden].filter(Boolean).map((m) => <span key={m} className="login-msg error small">{m}</span>)}
      </td>
    </tr>
  );
}

function BonusRow({ bonuses, monday, onSaved }: { bonuses: PayBonus[]; monday: string; onSaved: () => void }) {
  const [bonus, setBonus] = useState("");
  const [from, setFrom] = useState(bonuses.length ? todayIst() : monday);
  const s = useSubmit(["from_day", "bonus_inr"]);
  const { ref, hidden } = useHiddenErrors<HTMLTableRowElement>(s);
  const save = async () => {
    if (await s.run(() => http.put("/pay/bonus", { bonus_inr: Number(bonus), from_day: from }))) { setBonus(""); onSaved(); }
  };
  return (
    <tr ref={ref}>
      <td className="small">
        {bonuses.length === 0 && <span className="muted">None yet</span>}
        {bonuses.slice(0, 3).map((b) => (
          <div key={b.from_week}>{b.bonus_inr ? rupees(b.bonus_inr) : "No bonus"} from {dayText(b.from_week, { day: "numeric", month: "short", year: "numeric" })}</div>
        ))}
      </td>
      <td>
        <input type="number" min={0} step={1} value={bonus} onChange={(e) => setBonus(e.target.value)} aria-label="Weekly rating bonus" />
        {s.fields.bonus_inr && <span className="field-error" role="alert">{s.fields.bonus_inr}</span>}
      </td>
      <td>
        <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} aria-label="Bonus starts" />
        {s.fields.from_day && <span className="field-error" role="alert">{s.fields.from_day}</span>}
      </td>
      <td className="row-actions">
        <button className="primary" disabled={s.busy || !bonus || !from} onClick={save}>Save</button>
        {[s.error, ...hidden].filter(Boolean).map((m) => <span key={m} className="login-msg error small">{m}</span>)}
      </td>
    </tr>
  );
}
