import { useEffect, useState } from "react";

/** Simple hash routing so a reload keeps the view: #/ops (overview), #/ops/map (queue and live map), #/ops/12 (request 12 open),
 *  #/admin/hospitals, #/reports/sla, #/audit. */
export interface Route {
  view: "ops" | "bookings" | "patients" | "attendance" | "records" | "admin" | "reports" | "audit" | "case";
  page: string; // sub-page for admin and reports, the case id for the patient view and for the request open on Operations, "case-<id>" for the profiles of one SOS, "" otherwise
}

export function parseHash(hash: string): Route {
  const [view, page = ""] = hash.replace(/^#\/?/, "").split("/");
  if (view === "case" && /^\d+$/.test(page)) return { view: "case", page };
  if (view === "admin") return { view: "admin", page };
  if (view === "reports") return { view: "reports", page };
  if (view === "audit") return { view: "audit", page: "" };
  if (view === "bookings") return { view: "bookings", page }; // a booking id opens that booking
  if (view === "patients") return { view: "patients", page };
  if (view === "attendance") return { view: "attendance", page: "" };
  if (view === "records") return { view: "records", page: /^\d+$/.test(page) ? page : "" }; // a case id opens that patient record
  if (view === "ops" && (/^\d+$/.test(page) || page === "map")) return { view: "ops", page };
  return { view: "ops", page: "" };
}

/** Closing a request returns to the screen it was opened from: the overview, or the queue and live map. */
let opsMode: "" | "map" = "";
export function lastOpsMode(): "" | "map" {
  return opsMode;
}
export function setOpsMode(mode: "" | "map"): void {
  opsMode = mode;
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
