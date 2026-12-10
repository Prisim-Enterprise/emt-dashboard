import L from "leaflet";
import { useEffect } from "react";
import { CircleMarker, MapContainer, Polygon, TileLayer, useMap, useMapEvents } from "react-leaflet";
import type { GeoJsonGeometry } from "../../types";

const BENGALURU: [number, number] = [12.97, 77.63];
const TILES = (
  <TileLayer
    attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
  />
);

/** GeoJSON [lng, lat] -> Leaflet [lat, lng]. Polygon -> rings; MultiPolygon -> list of polygons (Leaflet reads the nesting). */
export function toLatLngs(g: GeoJsonGeometry): L.LatLngExpression[][] | L.LatLngExpression[][][] {
  const flip = (ring: unknown) => (ring as number[][]).map(([lng, lat]) => [lat, lng] as [number, number]);
  const polys = g.coordinates as number[][][][] | number[][][];
  return g.type === "Polygon"
    ? (polys as number[][][]).map(flip)
    : (polys as number[][][][]).map((p) => p.map(flip));
}

/** Pulls the geometry out of pasted GeoJSON (a Polygon, MultiPolygon or a Feature wrapping one), or explains what is wrong. */
export function parseGeoJson(text: string): { geometry?: GeoJsonGeometry; error?: string } {
  if (!text.trim()) return {};
  try {
    let g = JSON.parse(text);
    if (g?.type === "Feature") g = g.geometry;
    if (g?.type === "FeatureCollection") {
      if (g.features?.length !== 1) return { error: "The file has several features; paste just the ward's own." };
      g = g.features[0].geometry;
    }
    if (!g || (g.type !== "Polygon" && g.type !== "MultiPolygon")) return { error: "Expected a GeoJSON Polygon or MultiPolygon." };
    toLatLngs(g); // throws on a malformed structure
    return { geometry: g };
  } catch {
    return { error: "That is not valid GeoJSON." };
  }
}

function FitTo({ geometry }: { geometry: GeoJsonGeometry }) {
  const map = useMap();
  useEffect(() => {
    try {
      const bounds = L.polygon(toLatLngs(geometry) as L.LatLngExpression[][]).getBounds();
      if (bounds.isValid()) map.fitBounds(bounds, { padding: [20, 20], maxZoom: 16 });
    } catch {
      /* a malformed shape simply isn't framed */
    }
  }, [geometry, map]);
  return null;
}

export function BoundaryPreview({ geometry, others = [] }: { geometry: GeoJsonGeometry; others?: GeoJsonGeometry[] }) {
  return (
    <MapContainer center={BENGALURU} zoom={11} className="mini-map" scrollWheelZoom={false}>
      {TILES}
      {others.map((o, i) => (
        <Polygon key={i} positions={toLatLngs(o)} pathOptions={{ color: "#64748b", weight: 1, fillOpacity: 0.05 }} />
      ))}
      <Polygon positions={toLatLngs(geometry)} pathOptions={{ color: "#e11d48", weight: 2, fillOpacity: 0.15 }} />
      <FitTo geometry={geometry} />
    </MapContainer>
  );
}

function Clicks({ onPick }: { onPick: (lat: number, lng: number) => void }) {
  useMapEvents({ click: (e) => onPick(e.latlng.lat, e.latlng.lng) });
  return null;
}

function Recenter({ lat, lng }: { lat?: number; lng?: number }) {
  const map = useMap();
  useEffect(() => {
    if (lat != null && lng != null) map.setView([lat, lng], Math.max(map.getZoom(), 13));
    // only when the point is first known (editing an existing item), not on every click
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return null;
}

/** Click the map to place a point. The numbers stay editable in the form beside it. */
export function LocationPicker({ lat, lng, onChange }: { lat?: number; lng?: number; onChange: (lat: number, lng: number) => void }) {
  const has = lat != null && lng != null;
  return (
    <MapContainer center={has ? [lat, lng] : BENGALURU} zoom={has ? 14 : 11} className="mini-map picking" scrollWheelZoom={false}>
      {TILES}
      <Clicks onPick={(a, b) => onChange(Number(a.toFixed(6)), Number(b.toFixed(6)))} />
      <Recenter lat={lat} lng={lng} />
      {has && <CircleMarker center={[lat, lng]} radius={8} pathOptions={{ color: "#fff", weight: 2, fillColor: "#e11d48", fillOpacity: 1 }} />}
    </MapContainer>
  );
}
