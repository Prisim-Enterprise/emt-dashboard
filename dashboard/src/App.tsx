import { useCallback, useEffect, useState } from "react";
import { can, logout } from "./auth";
import { AdminView, adminPages } from "./components/admin/AdminView";
import { AuditView } from "./components/AuditView";
import { OperationsView } from "./components/OperationsView";
import { ChangePasswordDialog } from "./components/PasswordScreens";
import { TopBar, type NavTab } from "./components/TopBar";
import { href, useRoute, type Route } from "./router";
import type { Me } from "./types";
import { useLive } from "./useLive";

/** The signed-in shell: top bar with the views this user may open, hash routing, and the live feed shared by all views. */
export default function App({ user }: { user: Me }) {
  const live = useLive(user);
  const route = useRoute();
  const [toast, setToast] = useState<string | null>(null);
  const [changingPassword, setChangingPassword] = useState(false);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((t) => (t === msg ? null : t)), 5000);
  }, []);

  const allowed: Record<Route["view"], boolean> = {
    ops: can(user, "cases.view"),
    admin: adminPages(user).length > 0,
    audit: can(user, "config.audit_view"),
  };
  const first = (["ops", "admin", "audit"] as const).find((v) => allowed[v]);
  const view = allowed[route.view] ? route.view : first;

  // A view this user may not open (typed or bookmarked) falls back to their first allowed one.
  useEffect(() => {
    if (first && !allowed[route.view]) window.location.replace(href(first));
  });

  const tabs: NavTab[] = [
    allowed.ops && { key: "ops", label: "Operations", href: href("ops"), active: view === "ops" },
    allowed.admin && { key: "admin", label: "Admin", href: href("admin"), active: view === "admin" },
    allowed.audit && { key: "audit", label: "Audit log", href: href("audit"), active: view === "audit" },
  ].filter(Boolean) as NavTab[];

  return (
    <div className="app">
      <TopBar
        user={user} tabs={tabs} connected={live.connected} liveError={live.liveError}
        onChangePassword={() => setChangingPassword(true)} onLogout={() => logout()}
      />
      {live.liveError && (
        <div className="banner warn" role="status">{live.liveError} The page shows what was loaded; reload it to refresh.</div>
      )}
      {view === "ops" && <OperationsView user={user} live={live} notify={notify} />}
      {view === "admin" && <AdminView user={user} page={route.page} refresh={live.configVersion} />}
      {view === "audit" && <AuditView refresh={live.configVersion} />}
      {changingPassword && (
        <ChangePasswordDialog onClose={() => setChangingPassword(false)} onChanged={() => notify("Password changed.")} />
      )}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
