import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { ALARM_TYPES, ALERT_LABEL, isMuted, playAlarm } from "./alerts";
import { can, signOut } from "./auth";
import { AdminView, adminPages } from "./components/admin/AdminView";
import { AlertBell, AlertToasts, type AlertToast } from "./components/AlertBell";
import { AttendanceView } from "./components/AttendanceView";
import { RecordsView } from "./components/RecordsView";
import { AuditView } from "./components/AuditView";
import { OperationsView } from "./components/OperationsView";
import { PatientView } from "./components/PatientView";
import { ReportsView } from "./components/ReportsView";
import { ChangePasswordDialog } from "./components/PasswordScreens";
import { Sidebar, TopBar, type NavTab } from "./components/TopBar";
import { GlobalSearch } from "./components/GlobalSearch";
import { PatientsView } from "./components/PatientsView";
import { BookingsView } from "./components/BookingsView";
import { BookingReminders } from "./components/BookingReminders";
import { href, lastOpsMode, useRoute, type Route } from "./router";
import type { Me } from "./types";
import { useLive, type AlertHandler } from "./useLive";
import { useNow } from "./useLive";

/** The signed-in shell: top bar with the views this user may open, hash routing, and the live feed shared by all views. */
export default function App({ user }: { user: Me }) {
  const route = useRoute();
  const now = useNow();
  const [toast, setToast] = useState<string | null>(null);
  const [toasts, setToasts] = useState<AlertToast[]>([]);
  const toastKey = useRef(0);
  const [changingPassword, setChangingPassword] = useState(false);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((t) => (t === msg ? null : t)), 5000);
  }, []);

  const pushToast = useCallback((alert: AlertToast["alert"], text: string) => {
    const key = ++toastKey.current;
    setToasts((t) => [...t.slice(-2), { key, alert, text }]);
    window.setTimeout(() => setToasts((t) => t.filter((x) => x.key !== key)), 20000);
  }, []);

  // A critical alert (and any escalation) gets a toast; a new critical SOS also sounds the alarm unless muted.
  const onAlert = useCallback<AlertHandler>((event, alert, previous) => {
    const label = ALERT_LABEL[alert.alert_type] ?? alert.alert_type;
    const escalated = event === "updated" && alert.escalation_level > (previous?.escalation_level ?? 0);
    if (event === "created" && alert.severity === "CRITICAL") pushToast(alert, label);
    else if (escalated) pushToast(alert, `Escalated: ${label}`);
    if ((event === "created" || escalated) && ALARM_TYPES.has(alert.alert_type) && !isMuted()) playAlarm();
  }, [pushToast]);

  const live = useLive(user, onAlert);

  // The open request is part of the address (#/ops/<id>): the browser's Back button returns to the Operations page,
  // a reload keeps the request open, and the address can be shared with a colleague.
  const selectedId = route.view === "ops" && /^\d+$/.test(route.page) ? Number(route.page) : null;
  const selectCase = useCallback((id: number | null) => {
    window.location.hash = href("ops", id == null ? lastOpsMode() : String(id));
  }, []);
  const openCase = (id: number) => selectCase(id);
  const acknowledge = async (id: number) => {
    try {
      live.applyAlert(await api.ackAlert(id));
    } catch (e) {
      notify((e as Error).message);
    }
  };

  const allowed: Record<Route["view"], boolean> = {
    ops: can(user, "cases.view"),
    bookings: can(user, "bookings.view"),
    patients: can(user, "patients.view"),
    attendance: can(user, "attendance.view") || can(user, "roster.view"),
    records: can(user, "records.view"),
    admin: adminPages(user).length > 0,
    reports: can(user, "reports.view"),
    audit: can(user, "audit.view"),
    case: can(user, "cases.view") && can(user, "clinical.view"),
  };
  const first = (["ops", "bookings", "patients", "attendance", "records", "admin", "reports", "audit"] as const).find((v) => allowed[v]);
  const view = allowed[route.view] ? route.view : first;

  // A view this user may not open (typed or bookmarked) falls back to their first allowed one.
  useEffect(() => {
    if (first && !allowed[route.view]) window.location.replace(href(first));
  });

  const tabs: NavTab[] = [
    allowed.ops && { key: "ops", label: "Operations", href: href("ops"), active: view === "ops" || view === "case" },
    allowed.bookings && { key: "bookings", label: "Bookings", href: href("bookings"), active: view === "bookings" },
    allowed.patients && { key: "patients", label: "Patients", href: href("patients"), active: view === "patients" },
    allowed.attendance && { key: "attendance", label: can(user, "attendance.view") ? "Attendance" : "Roster", href: href("attendance"), active: view === "attendance" },
    allowed.records && { key: "records", label: "Records", href: href("records"), active: view === "records" },
    allowed.admin && { key: "admin", label: "Admin", href: href("admin"), active: view === "admin" },
    allowed.reports && { key: "reports", label: "Reports", href: href("reports"), active: view === "reports" },
    allowed.audit && { key: "audit", label: "Audit log", href: href("audit"), active: view === "audit" },
  ].filter(Boolean) as NavTab[];

  return (
    <div className="app shell">
      <Sidebar tabs={tabs} />
      <div className="app-main">
      <TopBar
        user={user} connected={live.connected} liveError={live.liveError}
        search={<GlobalSearch user={user} live={live} onOpenCase={openCase} />}
        extra={can(user, "alerts.view") && <AlertBell alerts={[...live.alerts.values()]} now={now} canAck={can(user, "alerts.ack")} onAck={acknowledge} onOpenCase={openCase} />}
        onChangePassword={() => setChangingPassword(true)} onLogout={() => signOut()}
      />
      {live.liveError && (
        <div className="banner warn" role="status">{live.liveError} The page shows what was loaded; reload it to refresh.</div>
      )}
      {view === "ops" && <OperationsView user={user} live={live} notify={notify} selectedId={selectedId} mapOpen={route.page === "map"} onSelect={selectCase} canAck={can(user, "alerts.ack")} onAck={acknowledge} />}
      {view === "case" && <PatientView key={route.page} user={user} caseId={Number(route.page)} live={live} now={now} onError={notify} />}
      {view === "bookings" && <BookingsView user={user} refresh={live.bookingsVersion} open={route.page} />}
      {view === "patients" && <PatientsView page={route.page} refresh={live.patientsVersion} />}
      {view === "attendance" && <AttendanceView user={user} refresh={live.attendanceVersion} />}
      {view === "records" && <RecordsView page={route.page} />}
      {view === "admin" && <AdminView user={user} page={route.page} refresh={live.configVersion} />}
      {view === "reports" && <ReportsView page={route.page} onOpenCase={openCase} />}
      {view === "audit" && <AuditView onOpenCase={openCase} />}
      </div>
      {changingPassword && (
        <ChangePasswordDialog onClose={() => setChangingPassword(false)} onChanged={() => notify("Password changed.")} />
      )}
      <AlertToasts toasts={toasts} onOpen={openCase} onDismiss={(key) => setToasts((t) => t.filter((x) => x.key !== key))} />
      {allowed.bookings && <BookingReminders refresh={live.bookingsVersion} now={now} />}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
