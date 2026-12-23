import { useCallback, useEffect, useState } from "react";
import type { AlertItem } from "./types";

export const ALERT_LABEL: Record<string, string> = {
  NEW_CRITICAL_SOS: "New critical SOS",
  ACCEPT_TIMEOUT: "Responder did not accept in time",
  NO_RESPONDER_AVAILABLE: "No responder available",
  AMBULANCE_NEEDED: "Bike needs an ambulance",
  SLA_ASSIGN_BREACH: "SLA: not assigned in time",
  SLA_ON_SCENE_BREACH: "SLA: not on scene in time",
  POSSIBLE_DUPLICATE: "Possible duplicate SOS",
  HOSPITAL_DECLINED: "Hospital declined the pre-alert",
  SOS_RATE_EXCEEDED: "Too many SOS from one app install",
  HOSPITAL_NO_RESPONSE: "Hospital has not answered the pre-alert",
  DOCTOR_DECISION_NEEDED: "New case: call the caller and decide",
  DOCTOR_NO_RESPONSE: "Doctor did not respond: dispatch decides",
  RESPONDER_SOS: "Rider / crew SOS: in danger",
  BIKE_DECLINED: "Bike declined the case",
  AMBULANCE_LOCATION_OFF: "Ambulance location turned off",
  AMBULANCE_NOT_TRACKED: "Ambulance not being tracked",
};

/** Alerts that also sound the alarm: a person must act on them right away. */
export const ALARM_TYPES = new Set(["NEW_CRITICAL_SOS", "AMBULANCE_NEEDED", "RESPONDER_SOS", "AMBULANCE_LOCATION_OFF", "AMBULANCE_NOT_TRACKED"]);

const SEVERITY_RANK = { CRITICAL: 0, WARNING: 1, INFO: 2 } as const;

/** Most severe first, then newest first. */
export function sortAlerts(list: AlertItem[]): AlertItem[] {
  return [...list].sort(
    (a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] || b.created_at.localeCompare(a.created_at) || b.id - a.id,
  );
}

// ---------------------------------------------------------------- sound
// Browsers only let a page play audio after the user has interacted with it, so the alarm is armed by the first
// click or key press. Until then the bell says so. The mute choice is remembered in this browser.

const MUTE_KEY = "emt.alerts.muted";
let audio: AudioContext | null = null;
const listeners = new Set<() => void>();

function unlock() {
  if (!audio) {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    audio = new Ctx();
  }
  void audio.resume().then(() => listeners.forEach((f) => f()));
}

/** Two short two-tone beeps. Returns false if the browser has not allowed sound yet. */
export function playAlarm(): boolean {
  if (!audio || audio.state !== "running") return false;
  const t0 = audio.currentTime;
  [0, 0.32].forEach((offset) =>
    [880, 660].forEach((freq, i) => {
      const osc = audio!.createOscillator();
      const gain = audio!.createGain();
      const start = t0 + offset + i * 0.14;
      osc.type = "square";
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.18, start + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.13);
      osc.connect(gain).connect(audio!.destination);
      osc.start(start);
      osc.stop(start + 0.14);
    }),
  );
  return true;
}

export function useAlarmSound() {
  const [muted, setMutedState] = useState(() => localStorage.getItem(MUTE_KEY) === "1");
  const [ready, setReady] = useState(() => audio?.state === "running");

  useEffect(() => {
    const sync = () => setReady(audio?.state === "running");
    listeners.add(sync);
    const arm = () => unlock();
    window.addEventListener("pointerdown", arm);
    window.addEventListener("keydown", arm);
    return () => {
      listeners.delete(sync);
      window.removeEventListener("pointerdown", arm);
      window.removeEventListener("keydown", arm);
    };
  }, []);

  const setMuted = useCallback((m: boolean) => {
    localStorage.setItem(MUTE_KEY, m ? "1" : "0");
    setMutedState(m);
    if (!m) unlock(); // un-muting is a click, so it also arms the sound
  }, []);
  return { muted, setMuted, ready };
}

/** Whether the alarm should sound now. Read at the moment an alert arrives, not at render time. */
export const isMuted = () => localStorage.getItem(MUTE_KEY) === "1";
