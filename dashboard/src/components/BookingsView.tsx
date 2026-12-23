import { useEffect, useState } from "react";
import { http } from "../api";
import { can } from "../auth";
import { actorLabel } from "../format";
import type { Me } from "../types";
import { istTime } from "./ReportsView";

/** A customer booking as staff see it (GET /api/bookings). Times are UTC; shown in India time. */
/** Overdue: the visit's time has come (or gone) and nobody was ever assigned to it. Shown in red everywhere. */
export function isOverdue(b: Booking, now = Date.now()): boolean {
  return b.status !== "cancelled" && !b.assignedTo && Date.parse(b.slot.start) <= now;
}

export interface Booking {
  id: string;
  reference: string;
  option: string;
  kind: string;
  patientName: string;
  address: { addressLine?: string; landmark?: string | null; lat?: number | null; lng?: number | null };
  slot: { start: string; end: string };
  priceInr: number;
  status: "confirmed" | "completed" | "cancelled";
  notes: string | null;
  assignedTo: string | null;
  assignedPhone: string | null;
  contactPhone: string | null;
  cancelledAt: string | null;
  cancelReason: string | null;
  cancelledBy: "customer" | "staff" | null;
  paymentMode: "payNow" | "payLater";
  paymentStatus: "pending" | "paid" | "refundInitiated" | "refunded";
  payment: { method?: string; receiptNumber?: string; paidAt?: string } | null;
  createdAt: string;
  feedback: { rating: number; comment: string | null; at: string } | null;
  events?: { action: string; actor: string; note: string | null; at: string }[];
}

/** One line for the list: who cancelled and why. */
const cancelledText = (b: Booking) => `By ${b.cancelledBy === "customer" ? "customer" : "staff"}: ${b.cancelReason ?? "no reason given"}`;

export const SERVICE: Record<string, string> = {
  generalPhysician: "Doctor visit", doctorFollowUp: "Doctor follow-up", injection: "Injection", woundDressing: "Wound dressing",
  elderCare: "Elder care", firstAid: "First aid", sampleCollection: "Sample collection", vitalsCheck: "Vitals check",
  basicAmbulance: "Basic ambulance", advancedAmbulance: "Advanced ambulance", dischargeDrop: "Discharge drop",
  neonatalAmbulance: "Neonatal ambulance", hearseVan: "Hearse van", freezerBox: "Freezer box",
};
const KIND: Record<string, string> = {
  doctorVisit: "Doctor", nurseVisit: "Nurse", responderCare: "Responder", ambulance: "Ambulance", deceasedCare: "Funeral",
};
const PAYMENT: Record<Booking["paymentStatus"], string> = {
  pending: "Not paid", paid: "Paid", refundInitiated: "Refund started", refunded: "Refunded",
};
const ACTION: Record<string, string> = {
  CREATED: "Booked", RESCHEDULED: "Rescheduled", CANCELLED: "Cancelled", PAID: "Paid online", MARKED_PAID: "Marked paid",
  ASSIGNED: "Assigned", REFUND_STARTED: "Refund started", REFUND_BY_HAND: "Refund by hand", FEEDBACK: "Rated by the customer",
};

const todayIst = () => new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
export const slotText = (b: Booking) =>
  `${istTime(b.slot.start)} – ${new Date(b.slot.end).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false })}`;

const istDay = (iso: string) => new Date(iso).toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
const istClock = (iso: string) => new Date(iso).toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour: "2-digit", minute: "2-digit", hour12: false });
const shiftMonth = (month: string, by: number) => {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(Date.UTC(y, m - 1 + by, 1));
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, "0")}`;
};

/** One month of bookings as a calendar (India time), Monday first. A booking opens its panel; a day's number opens that day's list. */
function Calendar({ month, bookings, selected, onOpen, onDay }: { month: string; bookings: Booking[]; selected: string | null; onOpen: (id: string) => void; onDay: (day: string) => void }) {
  const [y, m] = month.split("-").map(Number);
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const lead = (new Date(Date.UTC(y, m - 1, 1)).getUTCDay() + 6) % 7; // empty cells before the 1st
  const byDay = new Map<string, Booking[]>();
  for (const b of [...bookings].sort((a, c) => a.slot.start.localeCompare(c.slot.start))) {
    const d = istDay(b.slot.start);
    byDay.set(d, [...(byDay.get(d) ?? []), b]);
  }
  const today = todayIst();
  return (
    <div className="cal" data-testid="bookings-calendar">
      {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => <div key={d} className="cal-head">{d}</div>)}
      {Array.from({ length: lead }, (_, i) => <div key={`e${i}`} className="cal-cell empty" />)}
      {Array.from({ length: days }, (_, i) => {
        const day = `${month}-${String(i + 1).padStart(2, "0")}`;
        const list = byDay.get(day) ?? [];
        return (
          <div key={day} className={`cal-cell${day === today ? " today" : ""}${day < today ? " past" : ""}`}>
            <button className="cal-day link" onClick={() => onDay(day)} title="Show this day as a list">{i + 1}{list.length ? <span className="muted"> · {list.length}</span> : null}</button>
            {list.slice(0, 4).map((b) => (
              <button key={b.id} className={`cal-item booking-${b.status}${selected === b.id ? " selected" : ""}${b.status === "confirmed" && !b.assignedTo ? " unassigned" : ""}${isOverdue(b) ? " overdue" : ""}`}
                onClick={() => onOpen(b.id)} title={`${SERVICE[b.option] ?? b.option} · ${b.patientName} · ${b.status}${isOverdue(b) ? " · overdue, nobody was assigned" : b.status === "confirmed" && !b.assignedTo ? " · not assigned" : ""}`}>
                <b>{istClock(b.slot.start)}</b> {SERVICE[b.option] ?? b.option}
              </button>
            ))}
            {list.length > 4 && <button className="cal-more link" onClick={() => onDay(day)}>+{list.length - 4} more</button>}
          </div>
        );
      })}
    </div>
  );
}

export function BookingsView({ user, refresh, open = "" }: { user: Me; refresh: number; open?: string }) {
  const [mode, setMode] = useState<"list" | "calendar">("calendar");
  const [month, setMonth] = useState(() => todayIst().slice(0, 7));
  const [showServices, setShowServices] = useState(false);
  const [scope, setScope] = useState<"current" | "all">("current");
  const [day, setDay] = useState("");
  const [kind, setKind] = useState("");
  const [list, setList] = useState<Booking[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    const q = new URLSearchParams(mode === "calendar" ? { scope: "all", month } : { scope, ...(day ? { day } : {}) });
    http.get<Booking[]>(`/bookings?${q}`)
      .then((b) => { if (live) { setList(b); setError(null); } })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [scope, day, refresh, mode, month]);

  // A reminder pop-up links to #/bookings/<id>: open that booking.
  useEffect(() => { if (open) setSelected(open); }, [open]);

  const shown = (list ?? []).filter((b) => !kind || b.kind === kind);
  const ratings = shown.flatMap((b) => (b.feedback ? [b.feedback.rating] : []));
  const average = ratings.length ? (ratings.reduce((a, r) => a + r, 0) / ratings.length).toFixed(1) : null;
  const unassigned = shown.filter((b) => b.status === "confirmed" && !b.assignedTo).length;

  return (
    <div className="scroll-page">
      <div className="page bookings">
        <div className="page-head">
          <h2>Bookings</h2>
          <span className="muted small">Home visits, ambulances and funeral services booked in the customer app. Times are India time. Updates live.</span>
          <button onClick={() => setShowServices(!showServices)}>{showServices ? "Hide services and prices" : "Services and prices"}</button>
        </div>
        {showServices && <ServicesPanel canManage={can(user, "services.manage")} />}
        <div className="toolbar">
          <div className="seg-toggle" role="tablist" aria-label="How to show bookings">
            <button className={mode === "calendar" ? "on" : ""} onClick={() => setMode("calendar")}>Calendar</button>
            <button className={mode === "list" ? "on" : ""} onClick={() => setMode("list")}>List</button>
          </div>
          {mode === "calendar" && <>
            <button onClick={() => setMonth(shiftMonth(month, -1))} aria-label="Previous month">‹</button>
            <b className="cal-title">{new Date(`${month}-01T00:00:00Z`).toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" })}</b>
            <button onClick={() => setMonth(shiftMonth(month, 1))} aria-label="Next month">›</button>
            <button onClick={() => setMonth(todayIst().slice(0, 7))}>This month</button>
          </>}
          {mode === "list" && <>
          <select value={scope} onChange={(e) => setScope(e.target.value as "current" | "all")} aria-label="Which bookings">
            <option value="current">Upcoming (cancelled ones stay, marked)</option>
            <option value="all">All (including past)</option>
          </select>
          <label className="toggle inline">Day <input type="date" value={day} onChange={(e) => setDay(e.target.value)} /></label>
          <button onClick={() => setDay(todayIst())}>Today</button>
          {day && <button onClick={() => setDay("")}>Any day</button>}
          </>}
          <select value={kind} onChange={(e) => setKind(e.target.value)} aria-label="Service type">
            <option value="">All services</option>
            {Object.entries(KIND).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
          {list && <span className="muted small">{shown.length} shown{unassigned ? ` · ${unassigned} not assigned yet` : ""}{average ? ` · rated ${average} of 5 on average (${ratings.length})` : ""}</span>}
        </div>
        {error && <div className="login-msg error">{error}</div>}
        <div className="bookings-layout">
          {mode === "calendar" && (
            <Calendar month={month} bookings={shown} selected={selected} onOpen={setSelected}
              onDay={(d) => { setDay(d); setScope("all"); setMode("list"); }} />
          )}
          {mode === "list" && <table className="table">
            <thead><tr><th>When</th><th>Service</th><th>Patient</th><th>Where</th><th>Assigned</th><th>Payment</th><th>Status</th></tr></thead>
            <tbody>
              {shown.map((b) => (
                <tr key={b.id} className={`clickable${selected === b.id ? " selected" : ""}${b.status === "cancelled" ? " booking-row-cancelled" : ""}`} onClick={() => setSelected(b.id)}>
                  <td className="small nowrap">{slotText(b)}</td>
                  <td>{SERVICE[b.option] ?? b.option}<div className="muted small">{b.reference}</div></td>
                  <td>{b.patientName}</td>
                  <td className="small">{b.address.addressLine ?? "–"}</td>
                  <td>{b.assignedTo ?? (isOverdue(b) ? <span className="pill overduepill">Overdue · not assigned</span> : b.status === "confirmed" ? <span className="pill warnpill">Not assigned</span> : <span className="muted">–</span>)}</td>
                  <td className="small nowrap">₹{b.priceInr} · {PAYMENT[b.paymentStatus]}</td>
                  <td><span className={`pill booking-${b.status}`}>{b.status}</span>{b.status === "cancelled" && b.cancelledAt && <div className="small muted nowrap">{istTime(b.cancelledAt)}</div>}{b.status === "cancelled" && b.cancelledBy && <div className="small muted">{cancelledText(b)}</div>}{b.feedback && <div className="small nowrap" aria-label={`Rated ${b.feedback.rating} of 5`}>★ {b.feedback.rating} of 5</div>}</td>
                </tr>
              ))}
              {list && !shown.length && <tr><td colSpan={7} className="muted">No bookings match.</td></tr>}
            </tbody>
          </table>}
          {selected && (
            <BookingPanel id={selected} refresh={refresh} canManage={can(user, "bookings.manage")} onClose={() => setSelected(null)} />
          )}
        </div>
      </div>
    </div>
  );
}

function BookingPanel({ id, refresh, canManage, onClose }: { id: string; refresh: number; canManage: boolean; onClose: () => void }) {
  const [b, setB] = useState<Booking | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [staff, setStaff] = useState({ name: "", phone: "" });
  const [method, setMethod] = useState("cash");
  const [reason, setReason] = useState("");

  useEffect(() => {
    let live = true;
    http.get<Booking>(`/bookings/${id}`)
      .then((x) => { if (live) { setB(x); setError(null); } })
      .catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; };
  }, [id, refresh]);

  useEffect(() => { setStaff({ name: "", phone: "" }); setReason(""); }, [id]);

  const act = async (path: string, body: unknown) => {
    setBusy(true);
    try {
      setB(await http.post<Booking>(`/bookings/${id}/${path}`, body));
      setError(null);
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  if (!b) return <aside className="card booking-panel">{error ? <div className="login-msg error">{error}</div> : <span className="muted">Loading…</span>}</aside>;
  const open = b.status === "confirmed";
  const map = b.address.lat != null && b.address.lng != null ? `https://www.google.com/maps?q=${b.address.lat},${b.address.lng}` : null;

  return (
    <aside className="card booking-panel">
      <div className="row">
        <h3>{SERVICE[b.option] ?? b.option} · {b.reference}</h3>
        <button className="link" onClick={onClose} aria-label="Close">✕</button>
      </div>
      <div className="small">{slotText(b)}</div>
      <dl className="facts">
        <div><dt>Patient</dt><dd>{b.patientName}</dd></div>
        <div><dt>Customer phone</dt><dd>{b.contactPhone ? <a href={`tel:${b.contactPhone}`}>{b.contactPhone}</a> : <span className="muted">not given</span>}</dd></div>
        <div><dt>Address</dt><dd>{b.address.addressLine}{b.address.landmark ? ` (${b.address.landmark})` : ""}{map && <> · <a href={map} target="_blank" rel="noreferrer">map</a></>}</dd></div>
        {b.notes && <div><dt>Notes</dt><dd>{b.notes}</dd></div>}
        <div><dt>Price</dt><dd>₹{b.priceInr} · {b.paymentMode === "payNow" ? "pay online" : "pay at the visit"} · {PAYMENT[b.paymentStatus]}{b.payment?.method ? ` (${b.payment.method})` : ""}</dd></div>
        <div><dt>Assigned</dt><dd>{b.assignedTo ? <>{b.assignedTo}{b.assignedPhone && <> · <a href={`tel:${b.assignedPhone}`}>{b.assignedPhone}</a></>}</> : <span className="muted">nobody yet</span>}</dd></div>
        <div><dt>Status</dt><dd>{b.status}{b.cancelledAt ? ` · ${istTime(b.cancelledAt)}` : ""}</dd></div>
        {b.status === "cancelled" && b.cancelledBy && <div><dt>Cancelled by</dt><dd>{b.cancelledBy === "customer" ? "The customer in the app" : "EMT staff"} · {b.cancelReason ? <>Reason: <b>{b.cancelReason}</b></> : "No reason given"}</dd></div>}
        {b.feedback && <div><dt>Feedback</dt><dd><b>{b.feedback.rating} of 5</b>{b.feedback.comment ? ` · "${b.feedback.comment}"` : ""} <span className="muted">· {istTime(b.feedback.at)}</span></dd></div>}
      </dl>
      {error && <div className="login-msg error">{error}</div>}

      {canManage && open && (
        <>
          <form className="form" onSubmit={(e) => { e.preventDefault(); act("assign", { name: staff.name, phone: staff.phone.trim() || null }).then((ok) => ok && setStaff({ name: "", phone: "" })); }}>
            <h4>{b.assignedTo ? "Change who is going" : "Assign"}</h4>
            <div className="two">
              <input placeholder={`${KIND[b.kind] ?? "Staff"} name`} value={staff.name} onChange={(e) => setStaff({ ...staff, name: e.target.value })} required maxLength={80} />
              <input placeholder="Phone (optional)" value={staff.phone} onChange={(e) => setStaff({ ...staff, phone: e.target.value })} maxLength={20} />
            </div>
            <div className="actions"><button type="submit" disabled={busy || !staff.name.trim()}>Assign</button></div>
          </form>
          {b.paymentStatus === "pending" && (
            <form className="form" onSubmit={(e) => { e.preventDefault(); act("mark-paid", { method }); }}>
              <h4>Payment collected at the visit</h4>
              <div className="actions">
                <select value={method} onChange={(e) => setMethod(e.target.value)} aria-label="How it was paid">
                  <option value="cash">Cash</option><option value="upi">UPI</option><option value="card">Card</option>
                </select>
                <button type="submit" disabled={busy}>Mark ₹{b.priceInr} paid</button>
              </div>
            </form>
          )}
          <form className="form" onSubmit={(e) => { e.preventDefault(); if (window.confirm(`Cancel ${b.reference}? The customer is told the reason.`)) act("cancel", { reason }); }}>
            <h4>Cancel</h4>
            <input placeholder="Reason (the customer sees it)" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={300} />
            <div className="actions"><button type="submit" className="danger" disabled={busy || !reason.trim()}>Cancel booking</button></div>
            {b.paymentStatus === "paid" && <span className="muted small">Paid online: a full refund starts. Paid at the visit: refund it by hand.</span>}
          </form>
        </>
      )}

      <h4>History</h4>
      <ul className="history">
        {(b.events ?? []).map((e, i) => (
          <li key={i} className="small">
            <span className="muted">{istTime(e.at)}</span> · {ACTION[e.action] ?? e.action} · {actorLabel(e.actor)}{e.note ? ` · ${e.note}` : ""}
          </li>
        ))}
      </ul>
    </aside>
  );
}

/** A bookable service (GET /api/services): the same list the customer app shows. */
interface Service {
  option: string;
  category: string;
  priceInr: number;
  priceUnit: "visit" | "day";
  durationMinutes: number;
  active: boolean;
  updatedAt: string | null;
}

function ServicesPanel({ canManage }: { canManage: boolean }) {
  const [list, setList] = useState<Service[] | null>(null);
  const [prices, setPrices] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    http.get<Service[]>("/services").then(setList).catch((e: Error) => setError(e.message));
  }, []);

  const save = async (s: Service, body: { priceInr?: number; active?: boolean }, confirmText: string) => {
    if (!window.confirm(confirmText)) return;
    setBusy(s.option);
    try {
      const updated = await http.put<Service>(`/services/${s.option}`, body);
      setList((l) => (l ?? []).map((x) => (x.option === s.option ? updated : x)));
      setPrices((p) => { const { [s.option]: _, ...rest } = p; return rest; });
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="card">
      <h3>Services and prices</h3>
      <p className="muted small">
        What the customer app offers. A new price applies to new bookings at once; bookings already made keep their price.
        A paused service is hidden in the app and can't be booked; its existing bookings stay. Prices are in whole rupees, tax included.
      </p>
      {error && <div className="login-msg error">{error}</div>}
      <table className="table">
        <thead><tr><th>Service</th><th>Type</th><th>Price (₹)</th><th>Status</th><th>Changed</th></tr></thead>
        <tbody>
          {(list ?? []).map((s) => {
            const draft = prices[s.option] ?? String(s.priceInr);
            const value = Number(draft);
            const changed = draft !== String(s.priceInr);
            const valid = Number.isInteger(value) && value > 0 && value <= 100000;
            return (
              <tr key={s.option}>
                <td>{SERVICE[s.option] ?? s.option}<div className="muted small">{s.durationMinutes >= 1440 ? "per day" : `${s.durationMinutes} min`}</div></td>
                <td>{KIND[s.category] ?? s.category}</td>
                <td className="nowrap">
                  {canManage ? (
                    <form onSubmit={(e) => { e.preventDefault(); if (changed && valid) save(s, { priceInr: value }, `Change ${SERVICE[s.option] ?? s.option} from ₹${s.priceInr} to ₹${value}${s.priceUnit === "day" ? " per day" : ""}?`); }}>
                      <input type="number" min={1} max={100000} step={1} value={draft} aria-label={`Price of ${SERVICE[s.option] ?? s.option}`} style={{ width: 90 }}
                        onChange={(e) => setPrices({ ...prices, [s.option]: e.target.value })} />
                      {changed && <button type="submit" disabled={busy === s.option || !valid}>Save</button>}
                    </form>
                  ) : <>₹{s.priceInr}{s.priceUnit === "day" ? " / day" : ""}</>}
                </td>
                <td>
                  <span className={`pill ${s.active ? "on" : "off"}`}>{s.active ? "Bookable" : "Paused"}</span>
                  {canManage && (
                    <button className="link" disabled={busy === s.option}
                      onClick={() => save(s, { active: !s.active }, s.active
                        ? `Pause ${SERVICE[s.option] ?? s.option}? Customers can't book it until you resume it.`
                        : `Resume ${SERVICE[s.option] ?? s.option}? Customers can book it again.`)}>
                      {s.active ? "Pause" : "Resume"}
                    </button>
                  )}
                </td>
                <td className="small muted">{s.updatedAt ? istTime(s.updatedAt) : "–"}</td>
              </tr>
            );
          })}
          {!list && !error && <tr><td colSpan={5} className="muted">Loading…</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
