import { useEffect, useState } from "react";
import { http } from "../../api";
import type { AlertSetting, Priority, Rules } from "../../types";
import { Field, FormErrors, useHiddenErrors, useRemote, useSubmit } from "./ui";

const PRIORITIES: Priority[] = ["CRITICAL", "HIGH", "NORMAL"];
const STAFF_ROLES = ["ADMIN", "DISPATCH", "OPERATIONS", "DOCTOR", "AUDITOR"];

import { ALERT_LABEL } from "../../alerts";
import { EMERGENCY_LABEL } from "../../format";

export function RulesPage({ refresh }: { refresh: number }) {
  const rules = useRemote<Rules>("/rules", refresh);
  const alerts = useRemote<AlertSetting[]>("/alert-settings", refresh);
  return (
    <div className="page">
      <div className="page-head"><h2>Rules and alerts</h2></div>
      {(rules.error || alerts.error) && <div className="login-msg error">{rules.error ?? alerts.error}</div>}
      {rules.data && (
        <>
          <section className="card">
            <h3>SLA targets per priority</h3>
            <p className="muted small">Minutes counted from the moment the SOS arrives. Each case is judged by the target of its own priority.</p>
            <table className="table narrow">
              <thead><tr><th>Priority</th><th>Assigned within (min)</th><th>First responder on scene within (min)</th><th /></tr></thead>
              <tbody>
                {PRIORITIES.map((p) => <SlaRow key={p} priority={p} value={rules.data!.sla[p]} onSaved={rules.reload} />)}
              </tbody>
            </table>
          </section>
          <section className="card">
            <h3>Suggested priority per emergency type</h3>
            <p className="muted small">When an SOS names an emergency type, the case starts with this priority and a dispatcher confirms or changes it. A case with no type waits for manual triage. A change applies to the next case, not to cases already open. These are placeholders until operations confirms them.</p>
            <table className="table narrow">
              <thead><tr><th>Emergency type</th><th>Suggested priority</th><th /></tr></thead>
              <tbody>
                {Object.keys(EMERGENCY_LABEL).map((t) => <PriorityRuleRow key={t} type={t} value={rules.data!.priority?.[t] ?? "NORMAL"} onSaved={rules.reload} />)}
              </tbody>
            </table>
          </section>
          <DispatchForm value={rules.data.dispatch} onSaved={rules.reload} />
        </>
      )}
      <section className="card">
        <h3>Alerts</h3>
        <p className="muted small">Which events raise an alert and which roles receive it. An alert nobody acknowledges in time is also sent to the escalation roles. The accept timeout and automatic reassignment are under Dispatch rules.</p>
        {(alerts.data ?? []).map((a) => <AlertRow key={a.alert_type} alert={a} onSaved={alerts.reload} />)}
      </section>
    </div>
  );
}

function PriorityRuleRow({ type, value, onSaved }: { type: string; value: Priority; onSaved: () => void }) {
  const [priority, setPriority] = useState<Priority>(value);
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["priority"]);
  useEffect(() => setPriority(value), [value]);
  const save = async () => {
    const r = await s.run(() => http.put(`/admin/rules/priority/${type}`, { priority }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <tr>
      <td>{EMERGENCY_LABEL[type]}</td>
      <td>
        <select value={priority} onChange={(e) => setPriority(e.target.value as Priority)} aria-label={`${EMERGENCY_LABEL[type]} priority`}>
          {PRIORITIES.map((p) => <option key={p} value={p}>{p}</option>)}
        </select>
      </td>
      <td className="row-actions">
        <button className="primary" disabled={priority === value || s.busy} onClick={save}>Save</button>
        {saved && <span className="good small">Saved</span>}
        {s.error && <span className="login-msg error small">{s.error}</span>}
      </td>
    </tr>
  );
}

function SlaRow({ priority, value, onSaved }: { priority: Priority; value: { assign_min: number; on_scene_min: number }; onSaved: () => void }) {
  const [assign, setAssign] = useState(String(value.assign_min));
  const [scene, setScene] = useState(String(value.on_scene_min));
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["assign_min", "on_scene_min"]);
  const { ref, hidden } = useHiddenErrors<HTMLTableRowElement>(s);
  useEffect(() => { setAssign(String(value.assign_min)); setScene(String(value.on_scene_min)); }, [value.assign_min, value.on_scene_min]);
  const dirty = Number(assign) !== value.assign_min || Number(scene) !== value.on_scene_min;
  const save = async () => {
    const r = await s.run(() => http.put(`/admin/rules/sla/${priority}`, { assign_min: Number(assign), on_scene_min: Number(scene) }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <tr ref={ref}>
      <td><span className={`prio ${priority}`}>{priority}</span></td>
      <td><Field label="" error={s.fields.assign_min}><input value={assign} onChange={(e) => setAssign(e.target.value)} inputMode="decimal" aria-label={`${priority} assign minutes`} /></Field></td>
      <td><Field label="" error={s.fields.on_scene_min}><input value={scene} onChange={(e) => setScene(e.target.value)} inputMode="decimal" aria-label={`${priority} on-scene minutes`} /></Field></td>
      <td className="row-actions">
        <button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>
        {saved && <span className="good small">Saved</span>}
        <FormErrors submit={s} hidden={hidden} />
      </td>
    </tr>
  );
}

function DispatchForm({ value, onSaved }: { value: Rules["dispatch"]; onSaved: () => void }) {
  const [timeout, setTimeoutV] = useState(String(value.accept_timeout_sec));
  const [minBikes, setMinBikes] = useState(String(value.min_bikes_per_area));
  const [auto, setAuto] = useState(value.auto_reassign >= 1);
  const [radius, setRadius] = useState(String(value.duplicate_radius_m));
  const [window_, setWindow] = useState(String(value.duplicate_window_min));
  const [hospTimeout, setHospTimeout] = useState(String(value.hospital_response_timeout_min));
  const [bedStale, setBedStale] = useState(String(value.bed_stale_min));
  const [openSos, setOpenSos] = useState(String(value.max_open_sos_per_install));
  const [hourSos, setHourSos] = useState(String(value.max_sos_per_hour_per_install));
  const [docWait, setDocWait] = useState(String(value.doctor_decision_timeout_sec));
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["doctor_decision_timeout_sec", "max_open_sos_per_install", "max_sos_per_hour_per_install", "accept_timeout_sec", "min_bikes_per_area", "auto_reassign", "duplicate_radius_m", "duplicate_window_min", "hospital_response_timeout_min", "bed_stale_min"]);
  const { ref, hidden } = useHiddenErrors<HTMLElement>(s);
  useEffect(() => { setTimeoutV(String(value.accept_timeout_sec)); setMinBikes(String(value.min_bikes_per_area)); setAuto(value.auto_reassign >= 1); setRadius(String(value.duplicate_radius_m)); setWindow(String(value.duplicate_window_min)); setHospTimeout(String(value.hospital_response_timeout_min)); setBedStale(String(value.bed_stale_min)); setOpenSos(String(value.max_open_sos_per_install)); setHourSos(String(value.max_sos_per_hour_per_install)); setDocWait(String(value.doctor_decision_timeout_sec)); }, [value.doctor_decision_timeout_sec, value.max_open_sos_per_install, value.max_sos_per_hour_per_install, value.hospital_response_timeout_min, value.bed_stale_min, value.accept_timeout_sec, value.min_bikes_per_area, value.auto_reassign, value.duplicate_radius_m, value.duplicate_window_min]);
  const dirty = Number(timeout) !== value.accept_timeout_sec || Number(minBikes) !== value.min_bikes_per_area || auto !== (value.auto_reassign >= 1)
    || Number(radius) !== value.duplicate_radius_m || Number(window_) !== value.duplicate_window_min
    || Number(hospTimeout) !== value.hospital_response_timeout_min || Number(bedStale) !== value.bed_stale_min
    || Number(openSos) !== value.max_open_sos_per_install || Number(hourSos) !== value.max_sos_per_hour_per_install
    || Number(docWait) !== value.doctor_decision_timeout_sec;
  const save = async () => {
    const r = await s.run(() => http.put("/admin/rules/dispatch", { accept_timeout_sec: Number(timeout), min_bikes_per_area: Number(minBikes), auto_reassign: auto, duplicate_radius_m: Number(radius), duplicate_window_min: Number(window_), hospital_response_timeout_min: Number(hospTimeout), bed_stale_min: Number(bedStale), max_open_sos_per_install: Number(openSos), max_sos_per_hour_per_install: Number(hourSos), doctor_decision_timeout_sec: Number(docWait) }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <section className="card" ref={ref}>
      <h3>Dispatch rules</h3>
      <div className="two narrow">
        <Field label="Responder accept timeout (seconds)" error={s.fields.accept_timeout_sec} hint="5 to 3600">
          <input value={timeout} onChange={(e) => setTimeoutV(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label="Minimum bikes per area" error={s.fields.min_bikes_per_area} hint="Areas below this are flagged as coverage gaps">
          <input value={minBikes} onChange={(e) => setMinBikes(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <div className="two narrow">
        <Field label="Duplicate SOS radius (metres)" error={s.fields.duplicate_radius_m} hint="10 to 5000. A new case this close to an open one is flagged">
          <input value={radius} onChange={(e) => setRadius(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label="Duplicate SOS time window (minutes)" error={s.fields.duplicate_window_min} hint="1 to 240. How recent the other case must be">
          <input value={window_} onChange={(e) => setWindow(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <div className="two narrow">
        <Field label="Hospital response timeout (minutes)" error={s.fields.hospital_response_timeout_min} hint="1 to 120. A pre-alert nobody answered for this long raises an alert">
          <input value={hospTimeout} onChange={(e) => setHospTimeout(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label="Bed data counts as stale after (minutes)" error={s.fields.bed_stale_min} hint="5 to 10080 (120 = 2 hours). Older bed counts are marked on the map and in the picker">
          <input value={bedStale} onChange={(e) => setBedStale(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <div className="two narrow">
        <Field label="Open SOS per app install" error={s.fields.max_open_sos_per_install} hint="0 to 20 (0 = no limit). A second SOS while one is open is added to the open case as another caller">
          <input value={openSos} onChange={(e) => setOpenSos(e.target.value)} inputMode="numeric" />
        </Field>
        <Field label="SOS per hour per app install" error={s.fields.max_sos_per_hour_per_install} hint="0 to 200 (0 = no limit). Beyond this the SOS is still created, but flagged and dispatch is alerted">
          <input value={hourSos} onChange={(e) => setHourSos(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <div className="two narrow">
        <Field label="Doctor decision wait (seconds)" error={s.fields.doctor_decision_timeout_sec} hint="0 to 3600 (0 = no doctor step). A new case waits this long for the doctor to decide bike or ambulance, then goes to dispatch">
          <input value={docWait} onChange={(e) => setDocWait(e.target.value)} inputMode="numeric" />
        </Field>
      </div>
      <label className="toggle inline">
        <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
        Reassign automatically when a responder does not accept in time, or a bike declines (the next nearest one that has not been tried)
      </label>
      <FormErrors submit={s} hidden={hidden} />
      <div className="row-actions"><button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>{saved && <span className="good small">Saved</span>}</div>
    </section>
  );
}

function AlertRow({ alert, onSaved }: { alert: AlertSetting; onSaved: () => void }) {
  const [enabled, setEnabled] = useState(alert.enabled);
  const [roles, setRoles] = useState<string[]>(alert.roles);
  const [after, setAfter] = useState(String(alert.escalate_after_minutes));
  const [escRoles, setEscRoles] = useState<string[]>(alert.escalate_to_roles);
  const [saved, setSaved] = useState(false);
  const s = useSubmit(["roles", "enabled", "escalate_after_minutes", "escalate_to_roles"]);
  const { ref, hidden } = useHiddenErrors<HTMLDivElement>(s);
  useEffect(() => { setEnabled(alert.enabled); setRoles(alert.roles); setAfter(String(alert.escalate_after_minutes)); setEscRoles(alert.escalate_to_roles); }, [alert]);
  const same = (a: string[], b: string[]) => a.slice().sort().join() === b.slice().sort().join();
  const dirty = enabled !== alert.enabled || !same(roles, alert.roles) || Number(after) !== alert.escalate_after_minutes || !same(escRoles, alert.escalate_to_roles);
  const flip = (set: (f: (cur: string[]) => string[]) => void, r: string) => set((cur) => (cur.includes(r) ? cur.filter((x) => x !== r) : [...cur, r]));
  const save = async () => {
    const r = await s.run(() => http.put(`/admin/alert-settings/${alert.alert_type}`, { enabled, roles, escalate_after_minutes: Number(after), escalate_to_roles: escRoles }));
    if (r) { setSaved(true); onSaved(); window.setTimeout(() => setSaved(false), 2500); }
  };
  return (
    <div className="alert-row" ref={ref}>
      <label className="toggle inline"><input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} /> <b>{ALERT_LABEL[alert.alert_type] ?? alert.alert_type}</b></label>
      <div className="roles-col">
        <div className="roles">
          <span className="muted small">Sent to</span>
          {STAFF_ROLES.map((r) => (
            <label key={r} className="toggle inline"><input type="checkbox" checked={roles.includes(r)} onChange={() => flip(setRoles, r)} /> {r.charAt(0) + r.slice(1).toLowerCase()}</label>
          ))}
        </div>
        <div className="roles">
          <span className="muted small">If nobody acknowledges within</span>
          <Field label="" error={s.fields.escalate_after_minutes}>
            <input className="mini" value={after} onChange={(e) => setAfter(e.target.value)} inputMode="decimal" aria-label={`${alert.alert_type} escalate after minutes`} />
          </Field>
          <span className="muted small">min, also send to</span>
          {STAFF_ROLES.map((r) => (
            <label key={r} className="toggle inline"><input type="checkbox" checked={escRoles.includes(r)} onChange={() => flip(setEscRoles, r)} /> {r.charAt(0) + r.slice(1).toLowerCase()}</label>
          ))}
        </div>
      </div>
      <div className="row-actions">
        <button className="primary" disabled={!dirty || s.busy} onClick={save}>Save</button>
        {saved && <span className="good small">Saved</span>}
      </div>
      <FormErrors submit={s} hidden={hidden} />
    </div>
  );
}
