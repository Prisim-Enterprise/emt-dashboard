import { useEffect, useRef, useState } from "react";
import { http } from "../api";
import { href } from "../router";
import { SERVICE, slotText, type Booking } from "./BookingsView";

/** How long before a booking starts the team is reminded, in minutes (placeholders until operations confirms them). */
const LEADS = [15, 60];
const STORE = "emt.bookingReminders";
const ACK = "emt.bookingsAcknowledged";
const CHECKED = "emt.bookingsChecked";
/** A booking nobody is assigned to is asked about again this long after "Remind me again", from NAG_FROM_MIN before it starts. */
const NAG_EVERY_MS = 60_000;
const NAG_FROM_MIN = 60;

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

// Bookings someone on this computer has opened from a reminder (ids only): the repeating reminder stops for them here.
function checked(): Set<string> {
  try { return new Set(JSON.parse(localStorage.getItem(CHECKED) ?? "[]") as string[]); } catch { return new Set(); }
}
function markChecked(id: string): void {
  try { localStorage.setItem(CHECKED, JSON.stringify([...checked(), id].slice(-500))); } catch { /* the reminder may come again */ }
}

/**
 * A booking that is close (or has started) and has nobody assigned keeps coming back: "Remind me again" hides it for a
 * minute only. It stops when someone is assigned (for everyone), when the booking is opened from the reminder (on this
 * computer), or when the visit's time is over.
 *
 * Pop-up messages about customer bookings, on every screen, for staff who may see bookings:
 * one for every upcoming booking nobody here has answered yet (also one made while the dashboard was closed), and one 60 and
 * 15 minutes before a booking starts. Each stays until dismissed. The list comes from the server when the dashboard opens,
 * whenever a booking changes (the live "booking" message), when the live feed reconnects and when the tab is looked at again.
 */
export function BookingReminders({ refresh, now }: { refresh: number; now: number }) {
  const [list, setList] = useState<Booking[]>([]);
  const [pops, setPops] = useState<Pop[]>([]);
  const [looked, setLooked] = useState(0);
  const snoozed = useRef(new Map<string, number>());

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
        setPops((p) => p.filter((x) => l.some((b) => b.id === x.booking.id && b.slot.start === x.booking.slot.start && !(x.key.startsWith("nag:") && b.assignedTo))));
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
    const seenHere = checked();
    const nags: Pop[] = [];
    for (const b of list) {
      const start = Date.parse(b.slot.start);
      if (!b.assignedTo && !seenHere.has(b.id) && t >= start - NAG_FROM_MIN * 60000) {
        if ((snoozed.current.get(b.id) ?? 0) <= t) {
          const mins = Math.round((start - t) / 60000);
          const when = mins >= 60 ? "starts in 1 hour" : mins >= 1 ? `starts in ${mins} min` : "time has come";
          nags.push({ key: `nag:${b.id}`, title: `Booking ${when} · nobody assigned`, booking: b });
        }
        continue; // the repeating reminder replaces the two one-time ones
      }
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
    // Repeating reminders: put back the ones whose minute is over, and keep the minutes in their titles current.
    setPops((p) => {
      const rest = p.filter((x) => !x.key.startsWith("nag:") || nags.some((n) => n.key === x.key));
      const next = [...rest.map((x) => nags.find((n) => n.key === x.key) ?? x), ...nags.filter((n) => !rest.some((x) => x.key === n.key))];
      return next.length === p.length && next.every((x, i) => x.key === p[i].key && x.title === p[i].title) ? p : next;
    });
  }, [tick, list]);

  if (!pops.length) return null;
  const snooze = (key: string) => { if (key.startsWith("nag:")) snoozed.current.set(key.slice(4), Date.now() + NAG_EVERY_MS); };
  const dismiss = (key: string) => {
    if (key.startsWith("new:")) acknowledge([key.slice(4)]);
    snooze(key);
    setPops((p) => p.filter((x) => x.key !== key));
  };
  const open = (key: string, id: string) => {
    markChecked(id);
    const b = pops.find((x) => x.booking.id === id)?.booking;
    if (b) remember(LEADS.map((m) => `${b.id}:${b.slot.start}:${m}`)); // it has been looked at: no one-time reminders either
    setPops((p) => p.filter((x) => x.key !== key && x.key !== `nag:${id}`)); if (key.startsWith("new:")) acknowledge([id]);
  };
  const dismissAll = () => {
    acknowledge(pops.filter((x) => x.key.startsWith("new:")).map((x) => x.key.slice(4)));
    pops.forEach((x) => snooze(x.key));
    setPops([]);
  };
  return (
    <div className="booking-pops" role="alertdialog" aria-label="Booking reminders">
      {pops.slice(-4).map(({ key, title, booking: b }) => (
        <div key={key} className={`booking-pop${key.startsWith("new:") ? " new" : ""}${key.startsWith("nag:") ? " nag" : ""}`} data-testid="booking-pop">
          <div className="booking-pop-title">{title}</div>
          <div><b>{SERVICE[b.option] ?? b.option}</b> · {b.reference}</div>
          <div className="small">{slotText(b)}</div>
          <div className="small">{b.patientName}{b.address.addressLine ? ` · ${b.address.addressLine}` : ""}</div>
          <div className={`small ${b.assignedTo ? "muted" : "warn"}`}>{b.assignedTo ? `Assigned: ${b.assignedTo}` : "Nobody assigned yet"}</div>
          <div className="actions">
            <a className="button" href={href("bookings", b.id)} onClick={() => open(key, b.id)}>Open booking</a>
            <button onClick={() => dismiss(key)}>{key.startsWith("nag:") ? "Remind me again" : "OK"}</button>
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
