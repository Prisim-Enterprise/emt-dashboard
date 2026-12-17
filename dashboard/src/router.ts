import { useEffect, useState } from "react";

/** Simple hash routing so a reload keeps the view: #/ops, #/admin/hospitals, #/reports/sla, #/audit. */
export interface Route {
  view: "ops" | "bookings" | "patients" | "admin" | "reports" | "audit";
  page: string; // sub-page for admin and reports, "case-<id>" for the patients of one SOS, "" otherwise
}

export function parseHash(hash: string): Route {
  const [view, page = ""] = hash.replace(/^#\/?/, "").split("/");
  if (view === "admin") return { view: "admin", page };
  if (view === "reports") return { view: "reports", page };
  if (view === "audit") return { view: "audit", page: "" };
  if (view === "bookings") return { view: "bookings", page: "" };
  if (view === "patients") return { view: "patients", page };
  return { view: "ops", page: "" };
}

export function href(view: Route["view"], page = ""): string {
  return `#/${view}${page ? `/${page}` : ""}`;
}

export function navigate(view: Route["view"], page = ""): void {
  window.location.hash = href(view, page);
}

export function useRoute(): Route {
  const [route, setRoute] = useState(() => parseHash(window.location.hash));
  useEffect(() => {
    const on = () => setRoute(parseHash(window.location.hash));
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return route;
}
