import { useState } from "react";
import { http } from "../../api";
import type { Announcement, AnnouncementAudience } from "../../types";
import { ConfirmDialog, Field, FormErrors, useHiddenErrors, useRemote, useSubmit } from "./ui";

const APPS: { key: AnnouncementAudience; label: string; hint: string }[] = [
  { key: "USER_APP", label: "User app", hint: "Customers: shown in the app's notifications" },
  { key: "BIKE", label: "Biker app", hint: "Every bike responder" },
  { key: "AMBULANCE", label: "Ambulance app", hint: "Every ambulance crew" },
];
const LABEL = Object.fromEntries(APPS.map((a) => [a.key, a.label])) as Record<AnnouncementAudience, string>;
const when = (iso: string) => new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
const who = (actor: string) => actor.split(":").pop() ?? actor;

function Compose({ onSent }: { onSent: () => void }) {
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [to, setTo] = useState<AnnouncementAudience[]>([]);
  const [confirm, setConfirm] = useState(false);
  const [sent, setSent] = useState<string | null>(null);
  const s = useSubmit(["title", "body", "audiences"]);
  const { ref, hidden } = useHiddenErrors<HTMLElement>(s);
  const all = to.length === APPS.length;
  const toggle = (key: AnnouncementAudience) => setTo((cur) => (cur.includes(key) ? cur.filter((k) => k !== key) : [...cur, key]));
  const ready = title.trim() !== "" && body.trim() !== "" && to.length > 0;
  const names = APPS.filter((a) => to.includes(a.key)).map((a) => a.label).join(", ");

  const send = async () => {
    const r = await s.run(() => http.post<Announcement & { customer_inboxes: number }>("/admin/announcements", { title, body, audiences: to }));
    setConfirm(false);
    if (r) {
      setSent(`Sent to: ${names}.`);
      setTitle(""); setBody(""); setTo([]);
      onSent();
      window.setTimeout(() => setSent(null), 5000);
    }
  };

  return (
    <section className="card" ref={ref}>
      <h3>New announcement</h3>
      <div className="announce-form">
        <Field label="Title" error={s.fields.title}>
          <input value={title} maxLength={120} onChange={(e) => setTitle(e.target.value)} placeholder="Short heading" />
        </Field>
        <Field label="Message" error={s.fields.body} hint={`${body.length} / 2000`}>
          <textarea rows={4} value={body} maxLength={2000} onChange={(e) => setBody(e.target.value)} placeholder="What the app users should read" />
        </Field>
        <div className="field">
          <span className="announce-label">Send to</span>
          <div className="announce-apps">
            <label className={`announce-app all${all ? " on" : ""}`}>
              <input type="checkbox" checked={all} onChange={() => setTo(all ? [] : APPS.map((a) => a.key))} />
              <span><b>All apps</b></span>
            </label>
            {APPS.map((a) => (
              <label key={a.key} className={`announce-app${to.includes(a.key) ? " on" : ""}`}>
                <input type="checkbox" checked={to.includes(a.key)} onChange={() => toggle(a.key)} />
                <span><b>{a.label}</b><small>{a.hint}</small></span>
              </label>
            ))}
          </div>
          {s.fields.audiences && <div className="field-error">{s.fields.audiences}</div>}
        </div>
      </div>
      <FormErrors submit={s} hidden={hidden} />
      <div className="row-actions">
        <button className="primary" disabled={!ready || s.busy} onClick={() => { s.clear(); setConfirm(true); }}>Send announcement</button>
        {sent && <span className="good small">{sent}</span>}
      </div>
      {confirm && (
        <ConfirmDialog
          title="Send this announcement?"
          message={<><p><b>{title}</b></p><p className="announce-preview">{body}</p><p>It will go to: <b>{names}</b>.</p></>}
          confirmLabel="Send"
          onConfirm={send}
          onCancel={() => setConfirm(false)}
          busy={s.busy}
        />
      )}
    </section>
  );
}

export function AnnouncementsPage({ refresh }: { refresh: number }) {
  const list = useRemote<Announcement[]>("/admin/announcements", refresh);
  const [target, setTarget] = useState<Announcement | null>(null);
  const sub = useSubmit();

  const withdraw = async () => {
    if (!target) return;
    const r = await sub.run(() => http.post(`/admin/announcements/${target.id}/withdraw`));
    if (r) { setTarget(null); list.reload(); }
  };

  const rows = list.data ?? [];
  return (
    <div className="page">
      <div className="page-head">
        <h2>Announcements</h2>
        <button onClick={list.reload}>Refresh</button>
      </div>
      <p className="muted small">
        Send a message to the apps connected to this dashboard and choose which apps receive it. Apps that are open get it straight away; the others show it the next time they are opened.
        Do not put patient details in an announcement.
      </p>
      {list.error && <div className="login-msg error">{list.error}</div>}
      <Compose onSent={list.reload} />
      <section className="card">
        <h3>Sent announcements</h3>
        <table className="table announcements">
          <thead><tr><th>Sent</th><th>Announcement</th><th>Sent to</th><th>By</th><th>Status</th><th /></tr></thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id} className={a.active ? "" : "inactive"}>
                <td className="nowrap">{when(a.created_at)}</td>
                <td><b>{a.title}</b><div className="announce-preview muted">{a.body}</div></td>
                <td>{a.audiences.map((k) => <span key={k} className="pill partner announce-pill">{LABEL[k]}</span>)}</td>
                <td>{who(a.created_by)}</td>
                <td>{a.active ? <span className="pill on">Showing</span> : <span className="pill off" title={a.withdrawn_at ? `Withdrawn ${when(a.withdrawn_at)}` : ""}>Withdrawn</span>}</td>
                <td className="row-actions">{a.active && <button className="crit" onClick={() => { sub.clear(); setTarget(a); }}>Withdraw</button>}</td>
              </tr>
            ))}
            {list.data && rows.length === 0 && <tr><td colSpan={6} className="muted">No announcement has been sent yet.</td></tr>}
          </tbody>
        </table>
      </section>
      {target && (
        <ConfirmDialog
          title="Withdraw this announcement?"
          message={<><p><b>{target.title}</b></p><p>The apps will stop showing it. It stays in this list as withdrawn.</p></>}
          confirmLabel="Withdraw"
          danger
          onConfirm={withdraw}
          onCancel={() => setTarget(null)}
          error={sub.error}
          busy={sub.busy}
        />
      )}
    </div>
  );
}
