import L from "leaflet";
import { useEffect } from "react";
import { Circle, CircleMarker, MapContainer, Marker, Polygon, Polyline, TileLayer, Tooltip, useMap, useMapEvents } from "react-leaflet";
import { toLatLngs } from "./admin/maps";
import { STATUS_LABEL, ageLabel } from "../format";
import type { Area, Case, Hospital, Responder, Ward } from "../types";

const BENGALURU: [number, number] = [12.97, 77.63];

const iconCache = new Map<string, L.DivIcon>();
function icon(className: string, html: string, size: number): L.DivIcon {
  const key = `${className}|${html}|${size}`;
  let i = iconCache.get(key);
  if (!i) {
    i = L.divIcon({ className, html, iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
    iconCache.set(key, i);
  }
  return i;
}

function bikeColor(r: Responder) {
  if (r.status === "OFFLINE" || r.stale) return "#6b7280";
  return r.status === "BUSY" ? "#f59e0b" : "#22c55e";
}

function ClickToPick({ active, onPick }: { active: boolean; onPick: (p: { lat: number; lng: number }) => void }) {
  useMapEvents({
    click(e) {
      if (active) onPick({ lat: e.latlng.lat, lng: e.latlng.lng });
    },
  });
  return null;
}

function FlyToSelected({ c }: { c: Case | null }) {
  const map = useMap();
  const id = c?.id;
  useEffect(() => {
    if (c) map.flyTo([c.lat, c.lng], Math.max(map.getZoom(), 13), { duration: 0.6 });
    // Only when the selection changes, not on every update of the same case.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  return null;
}

interface Props {
  cases: Case[];
  responders: Responder[];
  hospitals: Hospital[];
  areas: Area[];
  /** Ward outlines to draw (empty when the layer is off). */
  wards?: Ward[];
  selected: Case | null;
  picking: boolean;
  /** Pulse markers of cases that need a dispatcher (only meaningful for users who dispatch). */
  pulse: boolean;
  onPick: (p: { lat: number; lng: number }) => void;
  onSelect: (id: number) => void;
  /** Draw a line from every assigned bike and ambulance to its case (the command centre), not only for the selected case. */
  allRoutes?: boolean;
}

export function MapView({ cases, responders, hospitals, areas, wards = [], selected, picking, pulse, onPick, onSelect, allRoutes = false }: Props) {
  const byId = new Map(responders.map((r) => [r.id, r]));
  const hospital = selected?.hospital_id ? hospitals.find((h) => h.id === selected.hospital_id) : undefined;
  const bike = selected?.bike_id ? byId.get(selected.bike_id) : undefined;
  const amb = selected?.ambulance_id ? byId.get(selected.ambulance_id) : undefined;

  return (
    <MapContainer center={BENGALURU} zoom={12} className={`map ${picking ? "picking" : ""}`} preferCanvas>
      <TileLayer
        attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
        url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
      />
      <ClickToPick active={picking} onPick={onPick} />
      <FlyToSelected c={selected} />

      {wards.filter((w) => w.boundary).map((w) => (
        <Polygon
          key={`w${w.id}`}
          positions={toLatLngs(w.boundary!)}
          pathOptions={{ color: "#a78bfa", weight: 1.5, fillOpacity: 0.05 }}
          interactive={false}
        />
      ))}

      {areas.map((a) => (
        <Circle
          key={`a${a.id}`}
          center={[a.lat, a.lng]}
          radius={2200}
          pathOptions={
            a.coverage_gap
              ? { color: a.bikes_available === 0 ? "#ef4444" : "#f59e0b", weight: 1.5, dashArray: "6 6", fillOpacity: 0.06 }
              : { color: "#64748b", weight: 0.6, fillOpacity: 0.02 }
          }
          interactive={false}
        >
          <Tooltip direction="center" permanent={a.coverage_gap} className="area-label">
            {a.name} {a.coverage_gap ? `· ${a.bikes_available}/${a.bikes_total} bikes` : ""}
          </Tooltip>
        </Circle>
      ))}

      {hospitals.map((h) => {
        // Age is recomputed from the timestamp so it keeps counting between refreshes.
        const age = h.beds_updated_at ? (Date.now() - Date.parse(h.beds_updated_at)) / 60000 : null;
        const stale = age == null || age > h.bed_stale_after_min;
        return (
        <Marker key={`h${h.id}`} position={[h.lat, h.lng]} icon={icon(`mk-hospital ${h.beds_available ? "" : "full"} ${stale ? "stale" : ""}`, "H", 22)}>
          <Tooltip>
            <b>{h.name}</b>
            <br />
            {h.beds_available} beds free · {h.specialties.replaceAll(",", ", ")}
            <br />
            <span className={stale ? "stale-text" : ""}>
              Beds updated {age == null ? "never" : `${ageLabel(age)} ago`}{stale ? " (stale: may be wrong)" : ""}
            </span>
          </Tooltip>
        </Marker>
        );
      })}

      {responders.map((r) =>
        r.type === "BIKE" ? (
          <CircleMarker
            key={`r${r.id}`}
            center={[r.lat, r.lng]}
            radius={r.status === "BUSY" ? 6 : 4.5}
            pathOptions={{ color: "#0b1220", weight: 1, fillColor: bikeColor(r), fillOpacity: 1 }}
          >
            <Tooltip>
              🏍 {r.code} · {r.status.toLowerCase()}
              {r.case_code ? ` on ${r.case_code}` : ""}
              {r.stale ? ` · GPS ${r.location_age_sec}s old` : ""}
            </Tooltip>
          </CircleMarker>
        ) : (
          <Marker
            key={`r${r.id}`}
            position={[r.lat, r.lng]}
            icon={icon(`mk-amb ${r.status.toLowerCase()} ${r.stale ? "stale" : ""}`, "A", 20)}
            zIndexOffset={500}
          >
            <Tooltip>
              🚑 {r.code} · {r.status.toLowerCase()}
              {r.case_code ? ` on ${r.case_code}` : ""}
            </Tooltip>
          </Marker>
        ),
      )}

      {cases.map((c) => (
        <Marker
          key={`c${c.id}`}
          position={[c.lat, c.lng]}
          icon={icon(`mk-case ${c.priority} ${pulse && c.needs_dispatcher ? "pulse" : ""} ${selected?.id === c.id ? "sel" : ""}`, "", 18)}
          zIndexOffset={1000}
          eventHandlers={{ click: () => onSelect(c.id) }}
        >
          <Tooltip>
            <b>{c.code}</b> · {c.priority}
            <br />
            {STATUS_LABEL[c.status]} · {c.description}
          </Tooltip>
        </Marker>
      ))}

      {allRoutes && cases.flatMap((c) => [c.bike_id, c.ambulance_id].map((rid) => {
        const r = rid != null ? responders.find((x) => x.id === rid) : undefined;
        return r ? <Polyline key={`route-${c.id}-${r.id}`} positions={[[r.lat, r.lng], [c.lat, c.lng]]} pathOptions={{ color: "#1f9d55", weight: 4, opacity: 0.8 }} /> : null;
      }))}
      {selected && bike && <Polyline positions={[[bike.lat, bike.lng], [selected.lat, selected.lng]]} pathOptions={{ color: "#f59e0b", weight: 3 }} />}
      {selected && amb && <Polyline positions={[[amb.lat, amb.lng], [selected.lat, selected.lng]]} pathOptions={{ color: "#3b82f6", weight: 3 }} />}
      {selected && hospital && (
        <Polyline
          positions={[[selected.lat, selected.lng], [hospital.lat, hospital.lng]]}
          pathOptions={{ color: "#e11d48", weight: 2, dashArray: "6 8" }}
        />
      )}
    </MapContainer>
  );
}
