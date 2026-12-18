import { createPortal } from "react-dom";
import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api";
import { EMERGENCY_LABEL, STATUS_LABEL } from "../format";
import type { Case, NearbyCase, Priority } from "../types";

interface Props {
  point: { lat: number; lng: number };
  canTriage: boolean; // the priority picker is only offered to users who may triage
  onCancel: () => void;
  onCreated: (c: Case) => void;
  /** The caller was added to an existing case; no new case was made. */
  onAttached: (c: Case) => void;
  onError: (msg: string) => void;
}

/** Logs an emergency that came in by phone instead of through the user app. */
export function NewCallDialog({ point, canTriage, onCancel, onCreated, onAttached, onError }: Props) {
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState<Priority | "">("");
  const [emergency, setEmergency] = useState("");
  const [busy, setBusy] = useState(false);
  // "Same incident?": open cases near the placed point. null = still looking; the form is usable meanwhile.
  const [nearby, setNearby] = useState<NearbyCase[] | null>(null);
  useEffect(() => {
    let on = true;
    api.nearby(point.lat, point.lng).then((l) => on && setNearby(l)).catch(() => on && setNearby([]));
    return () => { on = false; };
  }, [point.lat, point.lng]);

  async function attach(target: NearbyCase) {
    setBusy(true);
    try {
      onAttached(await api.addCaller(target.id, { caller_name: name || undefined, caller_phone: phone || undefined, description }));
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      let c = await api.createCase({
        ...point,
        description,
        caller_name: name || undefined,
        caller_phone: phone || undefined,
        source: "CALL",
        emergency_type: emergency || undefined,
      });
      if (priority && canTriage) c = await api.triage(c.id, priority);
      onCreated(c);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return createPortal(
    <div className="modal-backdrop" onClick={onCancel}>
      <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2>New phone call</h2>
        <p className="muted small">
          Location: {point.lat.toFixed(5)}, {point.lng.toFixed(5)}
        </p>
        <label>
          What happened?
          <textarea required autoFocus rows={3} value={description} onChange={(e) => setDescription(e.target.value)} />
        </label>
        {!!nearby?.length && (
          <div className="dup-found" role="group" aria-label="Same incident?">
            <b>Same incident?</b>
            <span className="muted small">Open cases close to this spot. If the caller is reporting one of them, add them to it instead of creating a new case.</span>
            {nearby.map((n) => (
              <div key={n.id} className="item">
                <div className="small">
                  <span className={`prio ${n.priority}`}>{n.priority}</span> <b>{n.code}</b> · {STATUS_LABEL[n.status]} · {n.distance_m} m away · {n.minutes_apart < 1 ? "just now" : `${Math.round(n.minutes_apart)} min ago`}
                </div>
                <div className="small">{n.description || "No description"}{n.caller_name ? ` (caller: ${n.caller_name})` : ""}</div>
                <div><button type="button" disabled={busy} onClick={() => void attach(n)}>Same incident: add caller to {n.code}</button></div>
              </div>
            ))}
          </div>
        )}
        <div className="two">
          <label>
            Caller name
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            Phone
            <input value={phone} inputMode="tel" maxLength={20} onChange={(e) => setPhone(e.target.value)} />
          </label>
        </div>
        <label>
          Emergency type (optional: sets the starting priority)
          <select value={emergency} onChange={(e) => setEmergency(e.target.value)}>
            <option value="">Not known</option>
            {Object.entries(EMERGENCY_LABEL).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select>
        </label>
        {canTriage && (
          <label>
            Priority (optional, overrides the suggestion)
            <select value={priority} onChange={(e) => setPriority(e.target.value as Priority | "")}>
              <option value="">Not yet</option>
              <option value="CRITICAL">Critical</option>
              <option value="HIGH">High</option>
              <option value="NORMAL">Normal</option>
            </select>
          </label>
        )}
        <div className="actions">
          <button type="button" onClick={onCancel}>
            Cancel
          </button>
          <button className="primary" disabled={busy}>
            {nearby?.length ? "Different incident: create new case" : "Create case"}
          </button>
        </div>
      </form>
    </div>,
    document.body, // outside the frosted panels: a blurred ancestor would trap a fixed pop-up inside itself
  );
}
