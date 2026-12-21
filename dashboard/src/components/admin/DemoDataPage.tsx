import { useState } from "react";
import { http } from "../../api";
import { useRemote, useSubmit } from "./ui";

interface DemoCounts { hospitals: number; vehicles: number; partners: number; logins: number; requests: number; open_requests: number; blocking: string[] }

const WORD = "REMOVE";

/** Admin only: delete the demo records a new database starts with, and the test requests raised so far. One way. */
export function DemoDataPage({ refresh }: { refresh: number }) {
  const counts = useRemote<DemoCounts>("/admin/demo-data", refresh);
  const [typed, setTyped] = useState("");
  const [done, setDone] = useState<DemoCounts | null>(null);
  const s = useSubmit(["confirm"]);
  const c = counts.data;
  const nothing = !!c && c.hospitals + c.vehicles + c.partners + c.logins + c.requests === 0;

  const remove = async () => {
    const r = await s.run(() => http.post<{ removed: DemoCounts }>("/admin/demo-data/remove", { confirm: typed }));
    if (r) { setDone(r.removed); setTyped(""); counts.reload(); }
  };

  return (
    <div className="page">
      <div className="page-head"><h2>Demo data</h2><button onClick={counts.reload}>Refresh</button></div>
      {counts.error && <div className="login-msg error">{counts.error}</div>}
      <section className="card">
        <h3>Still in the database</h3>
        <p className="muted small">
          A new database starts with demo hospitals, vehicles and a demo partner so the screens are not empty. Remove them before real use.
          The requests raised so far go off every screen too: they were test requests and refer to the demo vehicles and hospitals.
          Open ones are cancelled first. They are kept on record like any deleted request (Admin, Requests, Deleted requests).
        </p>
        {c && (
          <table className="table" data-testid="demo-counts">
            <tbody>
              <tr><td>Demo hospitals (with their doctors)</td><td>{c.hospitals}</td></tr>
              <tr><td>Demo bikes and ambulances</td><td>{c.vehicles}</td></tr>
              <tr><td>Demo partner network</td><td>{c.partners}</td></tr>
              <tr><td>Logins made for demo vehicles or hospitals</td><td>{c.logins}</td></tr>
              <tr><td>Requests so far (all of them)</td><td>{c.requests}{c.open_requests ? ` · ${c.open_requests} still open` : ""}</td></tr>
            </tbody>
          </table>
        )}
        <p className="muted small">
          Not touched: areas and wards, rules and alert settings, staff accounts, app installs, patient profiles, bookings and the audit log.
          A hospital or vehicle you have renamed or given a real crew is kept.
        </p>
      </section>
      {done && (
        <div className="login-msg" role="status" data-testid="demo-done">
          Removed {done.hospitals} hospitals, {done.vehicles} vehicles, {done.partners} partner, {done.logins} logins and {done.requests} requests.
          Add your real hospitals and vehicles under Hospitals and doctors, and Fleet.
        </div>
      )}
      {c && !nothing && (
        <section className="card">
          <h3>Remove demo data</h3>
          <div className="login-msg error" role="note">
            <b>Please read before removing.</b> This removes the records counted above for everyone, at once. It cannot be undone from the dashboard.
            Until you add real vehicles and hospitals, a new request can be received but there is nothing to assign to it.
            {c.open_requests > 0 && <> <b>{c.open_requests} request{c.open_requests === 1 ? " is" : "s are"} still open</b> and will be cancelled: make sure none of them is a real emergency.</>}
          </div>
          {c.blocking.length > 0 && (
            <div className="login-msg error" role="alert" data-testid="demo-blocking">
              Close these requests by hand first (a responder is with the patient, so they cannot be cancelled): {c.blocking.join(", ")}
            </div>
          )}
          <div className="form">
            <label>
              Type {WORD} to confirm
              <input value={typed} onChange={(e) => setTyped(e.target.value)} maxLength={20} autoComplete="off" />
            </label>
            {s.error && <div className="login-msg error" role="alert">{s.error}</div>}
            <div className="actions">
              <button className="danger" disabled={s.busy || typed !== WORD || c.blocking.length > 0} onClick={remove}>Remove demo data and test requests</button>
            </div>
          </div>
        </section>
      )}
      {nothing && !done && <p className="muted">There is no demo data and no request in the database.</p>}
    </div>
  );
}
