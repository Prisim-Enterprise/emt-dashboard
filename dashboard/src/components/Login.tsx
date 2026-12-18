import { useState, type FormEvent } from "react";
import { LoginError, login } from "../auth";
import { BodyFigure } from "./BodyFigure";
import emtLogo from "../assets/branding/emt_logo.png";
import { BrandMark } from "./icons";
import { StartupIntro } from "./StartupIntro";

const none = new Set<never>();
const noTint = new Map<never, never>();

/** Sign-in screen. `notice` explains why the user was sent back here (expired session, etc.). */
export function Login({ notice }: { notice: string | null }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<LoginError | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(username, password);
    } catch (err) {
      setError(err instanceof LoginError ? err : new LoginError("Sign-in failed. Try again."));
      setPassword("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-page">
      <StartupIntro />
      <div className="login-art" aria-hidden="true">
        <div className="brand">
          <span className="brand-logo"><BrandMark /></span>
          <div className="brand-title" style={{ color: "white" }}>Prisim<b>EMT</b></div>
        </div>
        <div>
          <h1>Every second, every patient, one screen.</h1>
          <p>Live SOS, bikes, ambulances, hospitals and the patient's vitals for Bengaluru's emergency medical teams.</p>
        </div>
        <div className="login-figure">
          <BodyFigure view="front" marks={[]} canMark={false} selected={null} onSelect={() => undefined}
            linked={none} vitalState={noTint} activeMark={null} onHoverMark={() => undefined} />
        </div>
      </div>
      <div className="login-side">
      <form className="login-card" onSubmit={submit}>
        <div className="login-brand">
          <img className="login-logo" src={emtLogo} alt="EMT" />
          <div className="login-tagline">Emergency Medical Team</div>
          <div className="muted small">Central dashboard · Bengaluru</div>
        </div>
        <h2>Sign in</h2>
        {notice && !error && <div className="login-msg info" role="status">{notice}</div>}
        {error && (
          <div className={`login-msg ${error.kind === "locked" ? "locked" : "error"}`} role="alert">
            {error.kind === "locked" && <b>Account locked. </b>}
            {error.message}
          </div>
        )}
        <label>
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoFocus autoComplete="username"
                 autoCapitalize="none" spellCheck={false} required />
        </label>
        <label>
          Password
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)}
                 autoComplete="current-password" required />
        </label>
        <button className="primary" disabled={busy || !username || !password}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      </div>
    </div>
  );
}
