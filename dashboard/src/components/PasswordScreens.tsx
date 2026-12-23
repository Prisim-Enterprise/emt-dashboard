import { useState, type FormEvent } from "react";
import { http } from "../api";
import { signOut, updateUser } from "../auth";
import type { Me } from "../types";
import { Modal } from "./admin/ui";
import { BrandMark } from "./icons";

const RULES = "At least 12 characters, and different from your current password.";

function ChangePasswordForm({ onDone, onCancel, forced }: { onDone: () => void; onCancel?: () => void; forced?: boolean }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (next !== again) return setError("The two new passwords do not match.");
    setBusy(true);
    setError(null);
    try {
      const me = await http.post<Me>("/me/password", { current_password: current, new_password: next });
      updateUser(me); // clears the "must change" state: the app opens
      onDone();
    } catch (err) {
      setError((err as Error).message); // the server's own rules and errors
      setBusy(false);
    }
  }

  return (
    <form className="form" onSubmit={submit}>
      <label className="field">
        <span>{forced ? "Temporary password (the one you just signed in with)" : "Current password"}</span>
        <input type="password" value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" autoFocus required />
      </label>
      <label className="field">
        <span>New password</span>
        <input type="password" value={next} onChange={(e) => setNext(e.target.value)} autoComplete="new-password" required />
        <span className="hint">{RULES}</span>
      </label>
      <label className="field">
        <span>Repeat new password</span>
        <input type="password" value={again} onChange={(e) => setAgain(e.target.value)} autoComplete="new-password" required />
      </label>
      {error && <div className="login-msg error" role="alert">{error}</div>}
      <div className="actions">
        {onCancel && <button type="button" onClick={onCancel}>Cancel</button>}
        <button className="primary" disabled={busy || !current || !next || !again}>{busy ? "Saving…" : "Change password"}</button>
      </div>
    </form>
  );
}

/** Shown instead of the whole app while the account has a temporary password. Nothing else works until it succeeds. */
export function ForcedPasswordChange({ user }: { user: Me }) {
  return (
    <div className="login-page">
      <div className="login-card">
        <div className="brand">
          <span className="brand-logo"><BrandMark /></span>
          <div>
            <div className="brand-title">Central Dashboard</div>
            <div className="muted small">Signed in as {user.display_name}</div>
          </div>
        </div>
        <h2>Choose a new password</h2>
        <div className="login-msg info" role="status">Your password was set or reset by an administrator. You must choose your own before you can continue.</div>
        <ChangePasswordForm forced onDone={() => undefined} />
        <button className="link" onClick={() => signOut()}>Sign out instead</button>
      </div>
    </div>
  );
}

export function ChangePasswordDialog({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  return (
    <Modal title="Change password" onClose={onClose}>
      <ChangePasswordForm onCancel={onClose} onDone={() => { onChanged(); onClose(); }} />
    </Modal>
  );
}
