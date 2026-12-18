import type { BodyRegion, Vitals } from "./types";

/**
 * How the patient view reads a vitals reading: an indicative adult range per measurement, and the body area each one
 * belongs to on the figure. These ranges are display hints only, not a diagnosis, and are placeholders until the
 * medical lead confirms them (like the SLA numbers in backend/app/config.py).
 */
export type VState = "NORMAL" | "HIGH" | "LOW" | "CRIT" | "NONE";

export type VitalKey = "bp" | "pulse" | "spo2" | "glucose" | "resp" | "temp" | "avpu";

export const VITAL_AREA: Record<VitalKey, BodyRegion[]> = {
  pulse: ["CHEST_L"],              // the heart
  bp: ["CHEST_L"],
  spo2: ["CHEST_L", "CHEST_R"],    // the lungs
  resp: ["CHEST_L", "CHEST_R"],
  glucose: ["ABDOMEN_UPPER"],      // pancreas
  avpu: ["HEAD"],                  // consciousness
  temp: ["HEAD", "CHEST_L", "CHEST_R", "ABDOMEN_UPPER", "ABDOMEN_LOWER"],
};

const band = (v: number | null | undefined, critLow: number, low: number, high: number, critHigh: number): VState => {
  if (v == null) return "NONE";
  if (v <= critLow || v >= critHigh) return "CRIT";
  if (v < low) return "LOW";
  if (v > high) return "HIGH";
  return "NORMAL";
};

export function vitalState(key: VitalKey, r: Vitals | undefined): VState {
  if (!r) return "NONE";
  switch (key) {
    case "pulse": return band(r.pulse, 40, 60, 100, 140);
    case "bp": {
      if (r.bp_systolic == null) return "NONE";
      const s = band(r.bp_systolic, 80, 90, 140, 180);
      const d = band(r.bp_diastolic, 40, 50, 90, 120);
      return s === "CRIT" || d === "CRIT" ? "CRIT" : s !== "NORMAL" ? s : d;
    }
    case "spo2": return r.spo2 == null ? "NONE" : r.spo2 < 90 ? "CRIT" : r.spo2 < 94 ? "LOW" : "NORMAL";
    case "glucose": return band(r.glucose_mgdl, 54, 70, 180, 400);
    case "resp": return band(r.resp_rate, 8, 12, 20, 30);
    case "temp": return band(r.temperature_c, 35, 36, 37.8, 40);
    case "avpu": return r.avpu == null ? "NONE" : r.avpu === "A" ? "NORMAL" : r.avpu === "V" ? "LOW" : "CRIT";
  }
}

export const STATE_LABEL: Record<VState, string> = { NORMAL: "Normal", HIGH: "High", LOW: "Low", CRIT: "Critical", NONE: "No reading" };

/** The newest reading that has this measurement. Readings arrive newest first. */
export function latestWith(rows: Vitals[], key: VitalKey): Vitals | undefined {
  const has: Record<VitalKey, (r: Vitals) => boolean> = {
    pulse: (r) => r.pulse != null, bp: (r) => r.bp_systolic != null, spo2: (r) => r.spo2 != null,
    glucose: (r) => r.glucose_mgdl != null, resp: (r) => r.resp_rate != null, temp: (r) => r.temperature_c != null,
    avpu: (r) => r.avpu != null,
  };
  return rows.find(has[key]);
}

/** Tint per body area from the newest readings: critical wins over a warning. */
export function areaStates(rows: Vitals[]): Map<BodyRegion, "warn" | "crit"> {
  const out = new Map<BodyRegion, "warn" | "crit">();
  for (const key of Object.keys(VITAL_AREA) as VitalKey[]) {
    const s = vitalState(key, latestWith(rows, key));
    if (s === "NORMAL" || s === "NONE") continue;
    for (const r of VITAL_AREA[key]) {
      if (s === "CRIT") out.set(r, "crit");
      else if (!out.has(r)) out.set(r, "warn");
    }
  }
  return out;
}
