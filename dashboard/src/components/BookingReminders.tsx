import { useEffect, useState } from "react";
import { http } from "../api";
import { href } from "../router";
import { SERVICE, slotText, type Booking } from "./BookingsView";

/** How long before a booking starts the team is reminded, in minutes (placeholders until operations confirms them). */
const LEADS = [15, 60];
const STORE = "emt.bookingReminders";
const ACK = "emt.bookingsAcknowledged";

interface Pop { key: string; title: string; booking: Booking }

// Which reminders this browser tab has already shown (booking ids and times only, no patient data), so a reload does not repeat them.
function shownKeys(): Set<string> {
  try { return new Set(JSON.parse(sessionStorage.getItem(STORE) ?? "[]") as string[]); } catch { return new Set(); }
}
function remember(keys: string[]): void {
  const all = [...shownKeys(), ...keys].slice(-300);
  try { sessionStorage.setItem(STORE, JSON.stringify(all)); } catch { /* storage full or blocked: the reminder may show again */ }
}

// Bookings whose "New booking" pop-up someone on this computer has already answered (ids only, no patient data). Kept after the
// tab closes, so a booking that came in while the dashboard was closed still pops up the next time it is opened.
function acknowledged(): Set<string> {
  try { return new Set(JSON.parse(localStorage.getItem(ACK) ?? "[]") as string[]); } catch { return new Set(); }
}
function acknowledge(ids: string[]): void {
  const all = [...acknowledged(), ...ids].slice(-500);
  try { localStorage.setItem(ACK, JSON.stringify(all)); } catch { /* storage full or blocked: the pop-up may show again */ }
}

/**
 * Pop-up messages about customer bookings, on every screen, for staff who may see bookings:
 * one for every upcoming booking nobody here has answered yet (also one made while the dashboard was closed), and one 60 and
 * 15 minutes before a booking starts. Each stays until dismissed. The list comes from the server when the dashboard opens,
 * whenever a booking changes (the live "booking" message), when the live feed reconnects and when the tab is looked at again.
 */
export function BookingReminders({ refresh, now }: { refresh: number; now: number }) {
  const [list, setList] = useState<Booking[]>([]);
  const [pops, setPops] = useState<Pop[]>([]);
  const [looked, setLooked] = useState(0);

  useEffect(() => {  // a tab that was in the background or asleep reads the list again when it is looked at
    const onShow = () => { if (document.visibilityState === "visible") setLooked((n) => n + 1); };
    document.addEventListener("visibilitychange", onShow);
    return () => document.removeEventListener("visibilitychange", onShow);
  }, []);

  useEffect(() => {
    let live = true;
    http.get<Booking[]>("/bookings?scope=upcoming")
      .then((l) => {
        if (!live) return;
        const done = acknowledged();
        const fresh = l.filter((b) => !done.has(b.id));
        if (fresh.length) setPops((p) => [...p, ...fresh.filter((b) => !p.some((x) => x.key === `new:${b.id}`)).map((b) => ({ key: `new:${b.id}`, title: "New booking", booking: b }))]);
        setList(l);
        // A booking that was cancelled or moved no longer needs its pop-up.
        setPops((p) => p.filter((x) => l.some((b) => b.id === x.booking.id && b.slot.start === x.booking.slot.start)));
      })
      .catch(() => undefined);
    return () => { live = false; };
  }, [refresh, looked]);

  const tick = Math.floor(now / 15000);
  useEffect(() => {
    const t = Date.now();
    const seen = shownKeys();
    const due: Pop[] = [];
    const marks: string[] = [];
    for (const b of list) {
      const start = Date.parse(b.slot.start);
      if (t >= start) continue;
      const lead = LEADS.find((m) => t >= start - m * 60000);
      if (lead == null) continue;
      const key = `${b.id}:${b.slot.start}:${lead}`;
      if (seen.has(key)) continue;
      marks.push(...LEADS.filter((m) => m >= lead).map((m) => `${b.id}:${b.slot.start}:${m}`)); // the earlier reminder is covered too
      const mins = Math.max(1, Math.round((start - t) / 60000));
      due.push({ key, title: `Booking starts in ${mins >= 60 ? "1 hour" : `${mins} min`}`, booking: b });
    }
    if (due.length) {
      remember(marks);
      setPops((p) => [...p.filter((x) => !due.some((d) => d.booking.id === x.booking.id && !x.key.startsWith("new:"))), ...due]);
    }
  }, [tick, list]);

  if (!pops.length) return null;
  const dismiss = (key: string) => {
    if (key.startsWith("new:")) acknowledge([key.slice(4)]);
    setPops((p) => p.filter((x) => x.key !== key));
  };
  const dismissAll = () => {
    acknowledge(pops.filter((x) => x.key.startsWith("new:")).map((x) => x.key.slice(4)));
    setPops([]);
  };
  return (
    <div className="booking-pops" role="alertdialog" aria-label="Booking reminders">
      {pops.slice(-4).map(({ key, title, booking: b }) => (
        <div key={key} className={`booking-pop${key.startsWith("new:") ? " new" : ""}`} data-testid="booking-pop">
          <div className="booking-pop-title">{title}</div>
          <div><b>{SERVICE[b.option] ?? b.option}</b> · {b.reference}</div>
          <div className="small">{slotText(b)}</div>
          <div className="small">{b.patientName}{b.address.addressLine ? ` · ${b.address.addressLine}` : ""}</div>
          <div className={`small ${b.assignedTo ? "muted" : "warn"}`}>{b.assignedTo ? `Assigned: ${b.assignedTo}` : "Nobody assigned yet"}</div>
          <div className="actions">
            <a className="button" href={href("bookings", b.id)} onClick={() => dismiss(key)}>Open booking</a>
            <button onClick={() => dismiss(key)}>OK</button>
          </div>
        </div>
      ))}
      {pops.length > 1 && (
        <div className="booking-pop-more">
          <span className="small muted">{pops.length > 4 ? `${pops.length - 4} more waiting` : ""}</span>
          <button onClick={dismissAll}>OK to all ({pops.length})</button>
        </div>
      )}
    </div>
  );
}
