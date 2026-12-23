import { can } from "../../auth";
import { href } from "../../router";
import type { Me } from "../../types";
import { AnnouncementsPage } from "./AnnouncementsPage";
import { FleetPage } from "./FleetPage";
import { HierarchyPage } from "./HierarchyPage";
import { HospitalsPage } from "./HospitalsPage";
import { InstallsPage } from "./InstallsPage";
import { RequestsPage } from "./RequestsPage";
import { ConnectedAppsPage } from "./ConnectedAppsPage";
import { DemoDataPage } from "./DemoDataPage";
import { RolesPage } from "./RolesPage";
import { RidersPage } from "./RidersPage";
import { RulesPage } from "./RulesPage";
import { UsersPage } from "./UsersPage";

interface AdminPage { key: string; label: string; permission: string }

// Each page appears only for the permission that lets it save changes; the server still checks every call.
const PAGES: AdminPage[] = [
  { key: "hierarchy", label: "Hierarchy", permission: "master.manage" },
  { key: "hospitals", label: "Hospitals and doctors", permission: "master.manage" },
  { key: "fleet", label: "Fleet", permission: "master.manage" },
  { key: "riders", label: "Riders", permission: "users.manage" },
  { key: "rules", label: "Rules and alerts", permission: "rules.manage" },
  { key: "users", label: "Users", permission: "users.manage" },
  { key: "roles", label: "Role permissions", permission: "roles.manage" },
  { key: "installs", label: "App installs", permission: "installs.manage" },
  { key: "apps", label: "Connected apps", permission: "apps.connect" },
  { key: "announcements", label: "Announcements", permission: "announcements.manage" },
  { key: "requests", label: "Requests", permission: "cases.delete" },
  { key: "demo", label: "Demo data", permission: "demo.remove" },
];

export const adminPages = (user: Me) => PAGES.filter((p) => can(user, p.permission));

export function AdminView({ user, page, refresh }: { user: Me; page: string; refresh: number }) {
  const pages = adminPages(user);
  const current = pages.find((p) => p.key === page) ?? pages[0];
  if (!current) return <div className="page"><p>Your role has no administration pages.</p></div>;
  return (
    <div className="admin">
      <nav className="subnav" aria-label="Administration">
        {pages.map((p) => (
          <a key={p.key} href={href("admin", p.key)} className={p.key === current.key ? "on" : ""}>{p.label}</a>
        ))}
      </nav>
      <div className="admin-body">
        {current.key === "hierarchy" && <HierarchyPage refresh={refresh} />}
        {current.key === "hospitals" && <HospitalsPage refresh={refresh} />}
        {current.key === "fleet" && <FleetPage me={user} refresh={refresh} />}
        {current.key === "riders" && <RidersPage refresh={refresh} />}
        {current.key === "rules" && <RulesPage refresh={refresh} />}
        {current.key === "installs" && <InstallsPage refresh={refresh} />}
        {current.key === "requests" && <RequestsPage refresh={refresh} />}
        {current.key === "apps" && <ConnectedAppsPage refresh={refresh} />}
        {current.key === "demo" && <DemoDataPage refresh={refresh} />}
        {current.key === "roles" && <RolesPage refresh={refresh} />}
        {current.key === "announcements" && <AnnouncementsPage refresh={refresh} />}
        {current.key === "users" && <UsersPage me={user} refresh={refresh} />}
      </div>
    </div>
  );
}
