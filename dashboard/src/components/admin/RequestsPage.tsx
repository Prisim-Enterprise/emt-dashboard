import { useState } from "react";
import { http } from "../../api";
import { STATUS_LABEL } from "../../format";
import type { Priority, Status } from "../../types";
import { Modal, useRemote, useSubmit } from "./ui";

interface StoredRequest {
  id: number; code: string; status: Status; priority: Priority; source: "APP" | "CALL"; area: string | null;
  created_at: string; closed_at: string | null; created_by: string | null; outcome: string | null; finished: boolean;
}
interface DeletedRequest {
  id: number; code: string; status: Status; priority: Priority; source: "APP" | "CALL"; area: string | null;
  created_at: string; deleted_at: string; deleted_by: string; delete_reason: string;
}

const REASON_MIN = 5;
const when = (iso: string | null) => (iso ? new Date(iso).toLocaleString("en-IN", { weekday: "short", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "");
const who = (actor: string | null) => (actor ? actor.split(":").pop() ?? actor : "");
const from = (r: { source: string; created_by: string | null }) => (r.created_by?.startsWith("user-app:") ? "User app" : r.source === "CALL" ? "Phone call" : "Dashboard");

function DeleteDialog({ target, onClose, onDeleted }: { target: StoredRequest; onClose: () => void; onDeleted: () => void }) {
  const [reason, setReason] = useState("");
  const s = useSubmit(["reason"]);
  const enough = reason.trim().length >= REASON_MIN;
  const remove = async () => {
    const r = await s.run(() => http.post(`/cases/${target.id}/delete`, { reason }));
    if (r) onDeleted();
  };
  return (
    <Modal title={`Delete request ${target.code}?`} onClose={onClose}>
      <div className="form">
        <div className="login-msg error" role="note">
          <b>Please read before deleting.</b> This request will be removed from the dashboard, the apps, the patient record and all reports, for everyone.
          If it was a mistake, an admin can restore it from <b>Deleted requests</b> on this page. Your name, the time and the reason you give are kept on record.
        </div>
        <label>
          Reason for deleting (required)
          <textarea rows={3} value={reason} maxLength={500} autoFocus onChange={(e) => setReason(e.target.value)} placeholder="For example: test request sent while checking the app" />
        </label>
        {(s.error || s.fields.reason) && <div className="login-msg error" role="alert">{s.fields.reason ?? s.error}</div>}
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="crit" disabled={!enough || s.busy} onClick={remove} title={enough ? "" : "Write the reason first"}>{s.busy ? "Deleting…" : "Delete request"}</button>
        </div>
      </div>
    </Modal>
  );
}

function RestoreDialog({ target, onClose, onRestored }: { target: DeletedRequest; onClose: () => void; onRestored: () => void }) {
  const [reason, setReason] = useState("");
  const s = useSubmit(["reason"]);
  const enough = reason.trim().length >= REASON_MIN;
  const bring = async () => {
    const r = await s.run(() => http.post(`/cases/${target.id}/restore`, { reason }));
    if (r) onRestored();
  };
  return (
    <Modal title={`Restore request ${target.code}?`} onClose={onClose}>
      <div className="form">
        <div className="login-msg" role="note">
          This request comes back exactly as it was, to the dashboard, the apps, Patient Records and all reports.
          It was deleted by <b>{who(target.deleted_by)}</b> on {when(target.deleted_at)} because: <i>{target.delete_reason}</i>.
          That stays in the Audit log together with your name, the time and the reason you give now.
        </div>
        <label>
          Reason for restoring (required)
          <textarea rows={3} value={reason} maxLength={500} autoFocus onChange={(e) => setReason(e.target.value)} placeholder="For example: deleted by mistake, it was a real emergency" />
        </label>
        {(s.error || s.fields.reason) && <div className="login-msg error" role="alert">{s.fields.reason ?? s.error}</div>}
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="primary" disabled={!enough || s.busy} onClick={bring} title={enough ? "" : "Write the reason first"}>{s.busy ? "Restoring…" : "Restore request"}</button>
        </div>
      </div>
    </Modal>
  );
}

export function RequestsPage({ refresh }: { refresh: number }) {
  const list = useRemote<StoredRequest[]>("/admin/requests", refresh);
  const deleted = useRemote<DeletedRequest[]>("/admin/requests/deleted", refresh);
  const [show, setShow] = useState<"all" | "open" | "finished">("all");
  const [search, setSearch] = useState("");
  const [target, setTarget] = useState<StoredRequest | null>(null);
  const [back, setBack] = useState<DeletedRequest | null>(null);

  const q = search.trim().toLowerCase();
  const rows = (list.data ?? []).filter((r) => (show === "all" || (show === "finished") === r.finished) && (!q || r.code.toLowerCase().includes(q)));
  const reload = () => { list.reload(); deleted.reload(); };
  return (
    <div className="page">
      <div className="page-head">
        <h2>Requests</h2>
        <button onClick={reload}>Refresh</button>
      </div>
      <p className="muted small">
        Every request as it is stored, newest first. Only an admin can delete one, only after it is finished (closed or cancelled), and only with a reason.
        A request that is still open has to be cancelled or closed in Operations first. A request deleted by mistake can be restored, with a reason, from Deleted requests below.
      </p>
      {(list.error || deleted.error) && <div className="login-msg error">{list.error ?? deleted.error}</div>}
      <section className="card">
        <div className="row-actions requests-tools">
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search request number…" />
          <select value={show} onChange={(e) => setShow(e.target.value as typeof show)}>
            <option value="all">All requests ({list.data?.length ?? 0})</option>
            <option value="open">Open</option>
            <option value="finished">Finished</option>
          </select>
        </div>
        <table className="table requests">
          <thead><tr><th>Request</th><th>Received</th><th>From</th><th>Area</th><th>Priority</th><th>Status</th><th>Finished</th><th /></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td><b>{r.code}</b></td>
                <td className="nowrap">{when(r.created_at)}</td>
                <td>{from(r)}</td>
                <td>{r.area ?? ""}</td>
                <td><span className={`prio ${r.priority}`}>{r.priority}</span></td>
                <td>{STATUS_LABEL[r.status] ?? r.status}</td>
                <td className="nowrap">{when(r.closed_at)}</td>
                <td className="row-actions">
                  {r.finished ? <button className="crit" onClick={() => setTarget(r)}>Delete</button> : <span className="muted small">Open</span>}
                </td>
              </tr>
            ))}
            {list.data && rows.length === 0 && <tr><td colSpan={8} className="muted">No requests to show.</td></tr>}
          </tbody>
        </table>
      </section>
      <section className="card">
        <h3>Deleted requests</h3>
        <table className="table requests">
          <thead><tr><th>Request</th><th>Received</th><th>Was</th><th>Deleted</th><th>By</th><th>Reason</th><th /></tr></thead>
          <tbody>
            {(deleted.data ?? []).map((d) => (
              <tr key={d.id} className="inactive">
                <td><b>{d.code}</b></td>
                <td className="nowrap">{when(d.created_at)}</td>
                <td>{STATUS_LABEL[d.status] ?? d.status}</td>
                <td className="nowrap">{when(d.deleted_at)}</td>
                <td>{who(d.deleted_by)}</td>
                <td className="reason">{d.delete_reason}</td>
                <td className="row-actions"><button onClick={() => setBack(d)}>Restore</button></td>
              </tr>
            ))}
            {deleted.data && deleted.data.length === 0 && <tr><td colSpan={7} className="muted">Nothing has been deleted.</td></tr>}
          </tbody>
        </table>
      </section>
      {back && <RestoreDialog target={back} onClose={() => setBack(null)} onRestored={() => { setBack(null); reload(); }} />}
      {target && <DeleteDialog target={target} onClose={() => setTarget(null)} onDeleted={() => { setTarget(null); reload(); }} />}
    </div>
  );
}
