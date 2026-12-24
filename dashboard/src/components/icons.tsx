import emtMark from "../assets/branding/emt_mark.png";

/** Small stroke icons drawn for this dashboard (24×24, currentColor). */
const P = {
  sos: "M12 3a6 6 0 0 0-6 6v4l-2 3h16l-2-3V9a6 6 0 0 0-6-6zM10 19a2 2 0 0 0 4 0",
  triage: "M9 4h6v3H9zM7 5H5v16h14V5h-2M9 12h6M9 16h4",
  bike: "M5.5 17.5a3 3 0 1 0 0-.01M18.5 17.5a3 3 0 1 0 0-.01M5.5 17.5 9 10h5l4.5 7.5M12 10l2-4h3M9 10l3 7.5",
  scene: "M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 7v5M9.5 9.5h5",
  ambulance: "M3 16V8h10v8M13 11h4l3 3v2h-7M6.5 18.5a1.8 1.8 0 1 0 0-.01M16.5 18.5a1.8 1.8 0 1 0 0-.01M8 10v4M6 12h4",
  hospital: "M4 21V7l8-4 8 4v14M9 21v-5h6v5M12 8v5M9.5 10.5h5",
  check: "M5 12.5 10 17 19 7",
  heart: "M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z",
  lungs: "M12 4v8M12 10c-1.5 1.5-3 1.5-3 1.5M12 10c1.5 1.5 3 1.5 3 1.5M8.5 8C6 8 4 13 4 17c0 2 1.5 3 3 2.5l3-1V11M15.5 8C18 8 20 13 20 17c0 2-1.5 3-3 2.5l-3-1V11",
  drop: "M12 3s6 6.5 6 11a6 6 0 0 1-12 0c0-4.5 6-11 6-11z",
  thermo: "M10 14V5a2 2 0 0 1 4 0v9a4 4 0 1 1-4 0zM12 9v7",
  brain: "M9 4a3 3 0 0 0-3 3 3 3 0 0 0-2 5 3 3 0 0 0 2 5 3 3 0 0 0 3 3h0V4zM15 4a3 3 0 0 1 3 3 3 3 0 0 1 2 5 3 3 0 0 1-2 5 3 3 0 0 1-3 3V4",
  wind: "M3 9h11a3 3 0 1 0-3-3M3 15h15a3 3 0 1 1-3 3M3 12h7",
  calendar: "M4 6h16v15H4zM4 10h16M8 3v4M16 3v4",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21c1.5-4 4.5-6 8-6s6.5 2 8 6",
  front: "M12 3a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM7 21v-8l-2-3 3-1h8l3 1-2 3v8",
  rotate: "M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5",
  close: "M6 6l12 12M18 6 6 18",
  back: "M15 5l-7 7 7 7",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  alert: "M12 3 2 20h20L12 3zM12 10v4M12 17v.01",
  plus: "M12 5v14M5 12h14",
  shield: "M12 3 5 6v5c0 5 3 8.5 7 10 4-1.5 7-5 7-10V6l-7-3z",
  pulse: "M3 12h4l2-5 4 10 2-5h6",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM20 20l-4-4",
  chev: "M9 5l7 7-7 7",
  trendup: "M3 17l6-6 4 4 8-8M15 7h6v6",
  trenddown: "M3 7l6 6 4-4 8 8M15 17h6v-6",
  send: "M21 3 3 10.5l7 3 3 7.5L21 3zM10 13.5 21 3",
  broadcast: "M12 12h.01M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9 9 0 0 0 0 13M18.5 5.5a9 9 0 0 1 0 13",
  expand: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  route: "M6 19a2 2 0 1 0 0-.01M18 5a2 2 0 1 0 0-.01M6 17V9a4 4 0 0 1 4-4h2M18 7v8a4 4 0 0 1-4 4h-2",
  moon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z",
  sun: "M12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M5 5l1.8 1.8M17.2 17.2 19 19M5 19l1.8-1.8M17.2 6.8 19 5",
  layers: "M12 3 3 8l9 5 9-5-9-5zM3 12l9 5 9-5M3 16l9 5 9-5",
  users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c1-3.5 3.5-5 6.5-5s5.5 1.5 6.5 5M16 4.5a3.5 3.5 0 0 1 0 6.5M18 15.2c1.8.7 3 2.3 3.5 4.8",
  calcheck: "M4 6h16v15H4zM4 10h16M8 3v4M16 3v4M9 15.5l2 2 4-4",
  chart: "M5 20v-9M10 20V5M15 20v-7M20 20V8",
  doc: "M6 3h9l4 4v14H6zM14 3v5h5M9 12h6M9 16h6",
  folder: "M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2.5h8.5A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5zM8 13.5h8",
  pin: "M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 12.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z",
  phone: "M6 3h4l1.5 5-2.5 1.5a12 12 0 0 0 5.5 5.5L16 12.5l5 1.5v4a2 2 0 0 1-2 2A16 16 0 0 1 4 5a2 2 0 0 1 2-2z",
};

export type IconName = keyof typeof P;

export function Icon({ name, size = 18, stroke = 1.8, className }: { name: IconName; size?: number; stroke?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={stroke}
      strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
      <path d={P[name]} />
    </svg>
  );
}

/** The EMT mark (the red cross in its swoosh), the same image the customer app uses. */
export function BrandMark({ size = 30 }: { size?: number }) {
  return <img src={emtMark} width={size} alt="" aria-hidden="true" style={{ display: "block" }} />;
}
