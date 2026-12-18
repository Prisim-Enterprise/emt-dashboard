import { createPortal } from "react-dom";
import { useState, type FormEvent } from "react";
import { api } from "../api";
import { OUTCOME_LABEL } from "../format";
import type { Case } from "../types";

interface Props {
  c: Case;
  /** Dispatch can also record the patient's feedback from a follow-up call. */
  canFeedback: boolean;
  onCancel: () => void;
  onClosed: (c: Case) => void;
  onError: (msg: string) => void;
}

/** Closing a case needs an outcome; feedback is optional and recorded right after. */
export function CloseCaseDialog({ c, canFeedback, onCancel, onClosed, onError }: Props) {
  const [outcome, setOutcome] = useState("");
  const [outcomeNote, setOutcomeNote] = useState("");
  const [rating, setRating] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      let closed = await api.close(c.id, outcome, outcomeNote || undefined);
      if (rating) {
        try {
          closed = await api.feedback(c.id, Number(rating), comment || undefined);
        } catch (err) {
          onError(`Case closed, but the feedback was not saved: ${(err as Error).message}`);
        }
      }
      onClosed(closed);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return createPortal(
    <div className="modal-backdrop" onClick={onCancel}>
      <form className="modal" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <h2>Close {c.code}</h2>
        <label>
          Outcome (required)
          <select required autoFocus value={outcome} onChange={(e) => setOutcome(e.target.value)}>
            <option value="">Choose the outcome…</option>
            {Object.entries(OUTCOME_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {outcome === "OTHER" && (
          <label>
            Describe the outcome
            <input required value={outcomeNote} maxLength={500} onChange={(e) => setOutcomeNote(e.target.value)} />
          </label>
        )}
        {canFeedback && (
          <fieldset className="outcome-box">
            <legend className="small muted">Feedback (optional, from a follow-up call)</legend>
            <label>
              Rating
              <select value={rating} onChange={(e) => setRating(e.target.value)}>
                <option value="">No feedback</option>
                {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{n} of 5</option>)}
              </select>
            </label>
            {rating && (
              <label>
                Comment
                <textarea rows={2} value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} />
              </label>
            )}
          </fieldset>
        )}
        <div className="actions">
          <button type="button" onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={busy || !outcome}>Close case</button>
        </div>
      </form>
    </div>,
    document.body, // outside the frosted panels: a blurred ancestor would trap a fixed pop-up inside itself
  );
}
