import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Case, Priority } from "../types";

interface Props {
  point: { lat: number; lng: number };
  canTriage: boolean; // the priority picker is only offered to users who may triage
  onCancel: () => void;
  onCreated: (c: Case) => void;
  onError: (msg: string) => void;
}

/** Logs an emergency that came in by phone instead of through the user app. */
export function NewCallDialog({ point, canTriage, onCancel, onCreated, onError }: Props) {
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [description, setDescription] = useState("");
  const [priority, setPriority] = useState<Priority | "">("");
  const [busy, setBusy] = useState(false);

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
      });
      if (priority && canTriage) c = await api.triage(c.id, priority);
      onCreated(c);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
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
        {canTriage && (
          <label>
            Priority (optional, can triage later)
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
            Create case
          </button>
        </div>
      </form>
    </div>
  );
}
