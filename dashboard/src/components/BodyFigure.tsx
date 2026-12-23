import type { KeyboardEvent, ReactNode } from "react";
import { FINDING_LABEL, REGION_LABEL } from "../body";
import type { BodyMark, BodyRegion } from "../types";
import bodyFront from "../assets/body-front.webp";

/**
 * The patient's body figure: a muscle anatomy illustration drawn for this dashboard (front and back): deep red
 * striated muscles, cream tendons and fascia,
 * split into the body areas of backend/app/body.py. The doctor clicks an area to mark it; marks show as pins,
 * vitals cards light up the organ area they belong to, and abnormal vitals tint it.
 *
 * Geometry is drawn for the viewer's left half only and mirrored for the other half. On the front view the
 * viewer's left is the patient's right; on the back view it is the patient's left.
 */
export type BodyView = "front" | "back";

const W = 360;
type Pair = [BodyRegion, BodyRegion]; // [viewer-left copy, mirrored copy]

interface Part {
  key: string;
  /** Sided parts: the regions of the two copies, per view (absent: not drawn on that view). */
  sided?: { front?: Pair; back?: Pair };
  /** Centre parts: one region for both halves (or the whole shape), per view. */
  center?: { front?: BodyRegion; back?: BodyRegion };
  d: string[];
  /** Drawn as is, not mirrored (head, face, neck). */
  whole?: boolean;
  anchor: [number, number];
  anchorBack?: [number, number];
  tone?: "tendon";
  /** Direction of the muscle fibres, in degrees from vertical (the mirrored half mirrors it). */
  grain?: number;
  fibers?: string[];
  /** Thin dark lines where one muscle meets the next. */
  creases?: string[];
}

const PARTS: Part[] = [
  { key: "head", center: { front: "HEAD", back: "HEAD" }, whole: true, anchor: [180, 28], anchorBack: [180, 50], grain: 0,
    d: ["M180,14 C200,14 212,30 212,54 C212,66 210,76 206,86 C202,98 192,108 180,110 C168,108 158,98 154,86 C150,76 148,66 148,54 C148,30 160,14 180,14 Z"] },
  { key: "face", center: { front: "FACE" }, whole: true, anchor: [180, 84], grain: 90,
    d: ["M180,44 C194,44 204,53 205,67 C205,84 198,98 180,106 C162,98 155,84 155,67 C156,53 166,44 180,44 Z"] },
  { key: "neck", center: { front: "NECK", back: "NECK" }, whole: true, anchor: [180, 122],
    d: ["M165,100 C167,113 165,124 157,135 L203,135 C195,124 193,113 195,100 C188,110 172,110 165,100 Z"],
    fibers: ["M168,106 C171,118 175,128 179,134", "M192,106 C189,118 185,128 181,134"] },
  { key: "traps", sided: { front: ["SHOULDER_R", "SHOULDER_L"] }, anchor: [140, 142], grain: 65,
    d: ["M163,128 C149,134 131,140 118,148 C130,153 146,153 157,149 C165,143 169,137 171,132 Z"] },
  { key: "deltoid", sided: { front: ["SHOULDER_R", "SHOULDER_L"], back: ["SHOULDER_L", "SHOULDER_R"] }, anchor: [110, 172], grain: 20,
    d: ["M117,148 C101,152 91,171 93,199 C99,209 110,211 116,205 C120,187 126,171 139,157 C132,152 124,150 117,148 Z"],
    fibers: ["M112,158 C106,172 104,186 106,200", "M124,160 C116,174 112,188 112,202"] },
  { key: "chest", sided: { front: ["CHEST_R", "CHEST_L"] }, anchor: [156, 182], grain: 70,
    d: ["M178,146 C160,143 141,149 134,160 C126,178 128,201 138,213 C152,221 168,221 178,215 Z"],
    fibers: ["M176,156 C160,160 148,168 140,178", "M176,172 C160,176 148,184 138,196", "M176,188 C162,192 150,200 141,208"] },
  { key: "abs-upper", center: { front: "ABDOMEN_UPPER" }, anchor: [180, 250],
    d: [
      "M160,222 L177,222 L177,248 L160,248 C158,240 158,230 160,222 Z",
      "M159,252 L177,252 L177,280 L159,280 C157,270 157,262 159,252 Z",
      "M136,215 C132,232 132,248 134,263 L156,263 C155,248 155,234 156,222 C150,220 142,218 136,215 Z",
    ],
    fibers: ["M140,226 L152,232", "M138,240 L152,246", "M138,254 L152,258"] },
  { key: "abs-lower", center: { front: "ABDOMEN_LOWER" }, anchor: [180, 312],
    d: [
      "M159,284 L177,284 L177,314 L160,314 C158,304 158,294 159,284 Z",
      "M160,318 L177,318 L177,356 C169,350 162,338 160,318 Z",
      "M134,267 C136,280 138,289 142,295 C147,301 152,305 157,307 L156,267 Z",
    ] },
  { key: "pelvis", center: { front: "PELVIS" }, anchor: [180, 356], grain: -30,
    d: ["M139,299 C135,321 143,345 159,361 C167,369 174,377 180,383 L180,362 C168,354 160,340 157,320 C150,314 144,307 139,299 Z"] },
  { key: "upper-back", center: { back: "UPPER_BACK" }, anchor: [180, 196], grain: 40,
    d: ["M178,132 C160,134 136,142 120,150 C126,176 132,206 140,236 C152,250 166,256 178,258 Z"],
    fibers: ["M174,146 C160,160 146,178 136,200", "M174,180 C162,196 152,214 142,230", "M170,140 C150,146 136,150 126,156"] },
  { key: "lower-back", center: { back: "LOWER_BACK" }, anchor: [180, 284],
    d: ["M140,240 C136,262 138,286 144,302 C156,308 168,310 178,310 L178,262 C166,260 152,254 140,240 Z"],
    fibers: ["M150,262 C156,276 162,290 170,302"] },
  { key: "upper-arm", sided: { front: ["UPPER_ARM_R", "UPPER_ARM_L"], back: ["UPPER_ARM_L", "UPPER_ARM_R"] }, anchor: [99, 244],
    d: ["M93,203 C84,224 80,251 83,281 C89,287 102,287 108,281 C113,256 117,228 116,209 C110,213 99,211 93,203 Z"],
    fibers: ["M97,214 C93,236 91,256 92,276"], creases: ["M106,214 C101,236 100,258 103,279"] },
  { key: "forearm", sided: { front: ["FOREARM_R", "FOREARM_L"], back: ["FOREARM_L", "FOREARM_R"] }, anchor: [87, 326],
    d: ["M83,283 C74,300 70,334 69,366 C75,371 85,371 90,367 C95,341 106,313 108,283 C100,289 89,289 83,283 Z"],
    fibers: ["M90,300 C84,322 78,342 75,362"], creases: ["M99,292 C94,314 87,340 82,364"] },
  { key: "hand", sided: { front: ["HAND_R", "HAND_L"], back: ["HAND_L", "HAND_R"] }, anchor: [74, 392],
    d: [
      "M69,368 C63,377 61,387 61,397 L85,399 C88,389 90,379 90,369 C84,373 75,373 69,368 Z",
      "M61,399 C59,409 58,418 59,426 C61,430 65,429 66,425 L67,400 Z",
      "M68,401 L67,431 C69,435 73,434 73,430 L74,401 Z",
      "M75,401 L75,430 C77,434 81,433 81,429 L80,400 Z",
      "M81,400 L82,423 C84,427 87,425 87,421 L85,399 Z",
      "M89,377 C94,383 96,393 94,403 C92,407 88,405 88,401 L87,386 Z",
    ],
    fibers: ["M66,376 L64,396", "M72,378 L71,398", "M78,378 L78,398", "M84,377 L83,397"] },
  { key: "thigh", sided: { front: ["THIGH_R", "THIGH_L"], back: ["THIGH_L", "THIGH_R"] }, anchor: [156, 432],
    d: ["M137,302 C128,322 124,350 127,384 C130,424 138,458 146,488 C152,498 170,500 176,490 C180,454 180,416 178,390 C170,380 163,372 159,363 C150,347 142,325 137,302 Z"],
    fibers: ["M140,340 C138,390 142,440 150,482"],
    creases: ["M147,340 C146,390 150,444 158,488", "M170,384 C173,424 172,460 167,488", "M177,436 C175,456 172,474 168,488"] },
  { key: "glutes", center: { back: "PELVIS" }, anchor: [180, 344], grain: 50,
    d: ["M144,306 C136,324 140,350 156,366 C166,374 174,378 180,378 L180,312 C168,312 156,310 144,306 Z"] },
  { key: "knee", sided: { front: ["KNEE_R", "KNEE_L"], back: ["KNEE_L", "KNEE_R"] }, anchor: [162, 506], tone: "tendon",
    d: ["M146,489 C152,498 170,500 176,490 C179,502 178,514 175,524 C166,528 154,528 147,522 C144,512 144,500 146,489 Z"],
    creases: ["M153,498 C156,492 168,492 171,498 C173,507 169,516 162,518 C155,516 151,507 153,498 Z"] },
  { key: "lower-leg", sided: { front: ["LOWER_LEG_R", "LOWER_LEG_L"], back: ["LOWER_LEG_L", "LOWER_LEG_R"] }, anchor: [158, 578],
    d: ["M147,521 C136,552 138,596 150,638 C156,646 166,646 170,638 C175,600 178,560 175,523 C166,527 154,527 147,521 Z"],
    fibers: ["M150,536 C144,566 146,598 153,628"], creases: ["M157,528 C153,560 153,596 157,634"] },
  { key: "foot", sided: { front: ["FOOT_R", "FOOT_L"], back: ["FOOT_L", "FOOT_R"] }, anchor: [152, 668],
    d: ["M150,642 C148,654 141,664 135,673 C130,680 131,687 138,689 L167,689 C172,685 174,677 173,668 C172,658 171,650 170,642 C164,646 156,646 150,642 Z"],
    fibers: ["M154,650 L146,680", "M160,650 L156,682", "M166,650 L165,682"],
    creases: ["M141,681 L141,689", "M148,682 L148,689", "M155,682 L155,689", "M162,682 L162,689"] },
];

const MIRROR = `translate(${W} 0) scale(-1 1)`;
const GRAINS = [...new Set(PARTS.map((p) => p.grain ?? 4))];

interface Copy { key: string; region: BodyRegion; part: Part; mirror: boolean; both: boolean; anchor: [number, number] }

/** The drawn copies for a view: each sided part twice (two regions), each centre part once (both halves). */
function copies(view: BodyView): Copy[] {
  const out: Copy[] = [];
  for (const p of PARTS) {
    if (p.sided) {
      const pair = p.sided[view];
      if (!pair) continue;
      out.push({ key: `${p.key}-l`, region: pair[0], part: p, mirror: false, both: false, anchor: p.anchor });
      out.push({ key: `${p.key}-r`, region: pair[1], part: p, mirror: true, both: false, anchor: [W - p.anchor[0], p.anchor[1]] });
    } else if (p.center) {
      const region = p.center[view];
      if (!region) continue;
      out.push({ key: p.key, region, part: p, mirror: false, both: !p.whole, anchor: (view === "back" && p.anchorBack) || p.anchor });
    }
  }
  return out;
}

/* ---------------------------------------------------------------- the front view: a rendered image with clickable areas
 * Coordinates are pixels of dashboard/src/assets/body-front.webp (1024 x 1536). The patient's right side is on the
 * viewer's left and is mirrored for the left side. Replace the image only with one in the same pose and size, or
 * move these shapes to match. */
const PW = 1024;
const PH = 1536;
type Spot = { d: string; a: [number, number] };
const PHOTO_CENTER: Partial<Record<BodyRegion, Spot>> = {
  HEAD: { d: "M512,22 C560,22 590,62 590,112 C590,160 565,205 512,212 C459,205 434,160 434,112 C434,62 464,22 512,22 Z", a: [512, 52] },
  FACE: { d: "M512,84 C548,84 566,104 566,136 C566,172 546,202 512,208 C478,202 458,172 458,136 C458,104 476,84 512,84 Z", a: [512, 150] },
  NECK: { d: "M468,196 L556,196 L580,252 L444,252 Z", a: [512, 228] },
  ABDOMEN_UPPER: { d: "M388,388 L430,412 L512,422 L594,412 L636,388 L628,505 L396,505 Z", a: [512, 462] },
  ABDOMEN_LOWER: { d: "M396,505 L628,505 L616,612 L512,640 L408,612 Z", a: [512, 572] },
  PELVIS: { d: "M408,612 L512,640 L616,612 L590,700 L512,772 L434,700 Z", a: [512, 700] },
};
const PHOTO_SIDE: [string, Spot][] = [
  ["SHOULDER", { d: "M444,252 L380,244 L322,275 L298,335 L296,396 L366,372 L396,302 Z", a: [348, 312] }],
  ["CHEST", { d: "M396,302 L444,252 L512,262 L512,422 L430,412 L388,388 L366,372 Z", a: [442, 346] }],
  ["UPPER_ARM", { d: "M296,396 L366,372 L388,388 L374,505 L346,522 L272,510 L280,440 Z", a: [330, 446] }],
  ["FOREARM", { d: "M272,510 L346,522 L368,512 L314,682 L240,682 L250,590 Z", a: [296, 594] }],
  ["HAND", { d: "M240,682 L314,682 L308,762 L292,852 L234,852 L198,762 Z", a: [264, 752] }],
  ["THIGH", { d: "M396,505 L408,612 L434,700 L512,772 L508,962 L496,1002 L404,1002 L376,880 L362,740 L374,600 Z", a: [440, 852] }],
  ["KNEE", { d: "M400,1002 L498,1002 L498,1092 L396,1092 Z", a: [454, 1046] }],
  ["LOWER_LEG", { d: "M396,1092 L498,1092 L494,1252 L474,1336 L412,1336 L384,1180 Z", a: [450, 1204] }],
  ["FOOT", { d: "M400,1336 L482,1336 L492,1442 L472,1492 L368,1492 L362,1452 Z", a: [430, 1420] }],
];
interface PhotoArea { region: BodyRegion; d: string; mirror: boolean; anchor: [number, number] }
const PHOTO_AREAS: PhotoArea[] = [
  // head first, face on top of it; then the limbs and the trunk
  ...(Object.entries(PHOTO_CENTER) as [BodyRegion, Spot][]).map(([region, s]) => ({ region, d: s.d, mirror: false, anchor: s.a })),
  ...PHOTO_SIDE.flatMap(([name, s]): PhotoArea[] => [
    { region: `${name}_R` as BodyRegion, d: s.d, mirror: false, anchor: s.a },
    { region: `${name}_L` as BodyRegion, d: s.d, mirror: true, anchor: [PW - s.a[0], s.a[1]] },
  ]),
];
const PHOTO_MIRROR = `translate(${PW} 0) scale(-1 1)`;

/** Where a region's pin goes on this view (the first copy that draws it). */
export function regionAnchor(view: BodyView, region: BodyRegion): [number, number] | null {
  if (view === "front") return PHOTO_AREAS.find((a) => a.region === region)?.anchor ?? null;
  return copies(view).find((c) => c.region === region)?.anchor ?? null;
}

export function regionsOn(view: BodyView): Set<BodyRegion> {
  return new Set(copies(view).map((c) => c.region));
}

function Shapes({ part, mirror, both, render }: { part: Part; mirror: boolean; both: boolean; render: (d: string, i: number) => ReactNode }) {
  const own = part.d.map((d, i) => render(d, i));
  if (both) return <>{own}<g transform={MIRROR}>{part.d.map((d, i) => render(d, i + 100))}</g></>;
  return mirror ? <g transform={MIRROR}>{own}</g> : <>{own}</>;
}

interface Props {
  view: BodyView;
  marks: BodyMark[];
  canMark: boolean;
  selected: BodyRegion | null;
  onSelect: (r: BodyRegion) => void;
  /** Areas lit by the vitals card under the pointer. */
  linked: Set<BodyRegion>;
  /** Areas tinted because a vital that belongs to them is out of range. */
  vitalState: Map<BodyRegion, "warn" | "crit">;
  activeMark: number | null;
  onHoverMark: (id: number | null) => void;
  /** The marked area whose details are open, and what a click on a dot does. */
  openRegion?: BodyRegion | null;
  onPickMark?: (r: BodyRegion) => void;
  /** Always the drawn figure, also for the front (the sign-in page's fallback picture). */
  drawn?: boolean;
}

/** Where a point of the figure sits inside its box: CSS percentages, and which half of the box it is in. */
export function figurePercent(view: BodyView, at: [number, number]): { style: { left: string; top: string }; rightHalf: boolean; lowerHalf: boolean } {
  const x = at[0] / (view === "front" ? PW : W);
  const y = at[1] / (view === "front" ? PH : 720);
  return { style: { left: `${x * 100}%`, top: `${y * 100}%` }, rightHalf: x >= 0.5, lowerHalf: y > 0.55 };
}

interface PinProps { region: BodyRegion; at: [number, number]; text: string; active: boolean; ids: number[] }

function Pins({ pins, scale, onPickMark, onHoverMark }: { pins: PinProps[]; scale: number; onPickMark?: (r: BodyRegion) => void; onHoverMark: (id: number | null) => void }) {
  return (
    <>
      {pins.map((p) => (
        <g key={p.region} className={`pin ${p.active ? "active" : ""}`} transform={`translate(${p.at[0]} ${p.at[1]}) scale(${scale})`}
          role={onPickMark ? "button" : undefined} tabIndex={onPickMark ? 0 : undefined} aria-label={`${p.text}. Show details`}
          onClick={onPickMark ? (e) => { e.stopPropagation(); onPickMark(p.region); } : undefined}
          onKeyDown={onPickMark ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onPickMark(p.region); } } : undefined}
          onMouseEnter={() => onHoverMark(p.ids[0])} onMouseLeave={() => onHoverMark(null)}>
          <title>{p.text}</title>
          <circle className="pin-halo" r="15" />
          <circle className="pin-dot" r="9.5" />
        </g>
      ))}
    </>
  );
}

export function BodyFigure({ view, marks, canMark, selected, onSelect, linked, vitalState, activeMark, onHoverMark, openRegion, onPickMark, drawn }: Props) {
  const photo = view === "front" && !drawn;
  const list = copies(view);
  const byRegion = new Map<BodyRegion, BodyMark[]>();
  for (const m of marks) byRegion.set(m.region, [...(byRegion.get(m.region) ?? []), m]);

  const key = (r: BodyRegion) => (e: KeyboardEvent) => {
    if (canMark && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onSelect(r); }
  };

  // One dot per marked region visible on this view; a click opens its details.
  const pins = [...byRegion.entries()].flatMap(([region, ms]) => {
    const at = photo ? PHOTO_AREAS.find((a) => a.region === region)?.anchor : list.find((c) => c.region === region)?.anchor;
    if (!at) return [];
    const text = `${REGION_LABEL[region]}: ${[...new Set(ms.map((m) => FINDING_LABEL[m.finding]))].join(", ")}`;
    const active = region === openRegion || ms.some((m) => m.id === activeMark);
    return [{ region, at, text, active, ids: ms.map((m) => m.id) }];
  });

  if (photo) {
    return (
      <svg viewBox={`0 0 ${PW} ${PH}`} className="body-svg photo" role="group" aria-label="Patient body figure, front view">
        <image href={bodyFront} width={PW} height={PH} />
        {PHOTO_AREAS.map((a) => {
          const state = vitalState.get(a.region);
          const cls = [
            "region", canMark && "can-mark", selected === a.region && "selected", linked.has(a.region) && "linked",
            byRegion.has(a.region) && "marked", state === "crit" && "vital-crit", state === "warn" && "vital-warn",
          ].filter(Boolean).join(" ");
          const n = byRegion.get(a.region)?.length ?? 0;
          return (
            <g
              key={a.region} className={cls} data-region={a.region} transform={a.mirror ? PHOTO_MIRROR : undefined}
              role={canMark ? "button" : undefined} tabIndex={canMark ? 0 : undefined}
              aria-label={`${REGION_LABEL[a.region]}${n ? `, ${n} mark${n > 1 ? "s" : ""}` : ""}`}
              onClick={canMark ? () => onSelect(a.region) : undefined} onKeyDown={key(a.region)}
            >
              <title>{REGION_LABEL[a.region]}</title>
              <path className="hl" d={a.d} />
            </g>
          );
        })}
        <Pins pins={pins} scale={PW / W} onPickMark={onPickMark} onHoverMark={onHoverMark} />
      </svg>
    );
  }

  return (
    <svg viewBox="0 0 360 720" className="body-svg" role="group" aria-label={`Patient body figure, ${view} view`}>
      <defs>
        <linearGradient id="bf-muscle" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#e58a74" />
          <stop offset="0.3" stopColor="#c94a3b" />
          <stop offset="0.7" stopColor="#a02c24" />
          <stop offset="1" stopColor="#701a15" />
        </linearGradient>
        <linearGradient id="bf-tendon" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fdf6ee" />
          <stop offset="0.5" stopColor="#f0dcc8" />
          <stop offset="1" stopColor="#cfa88c" />
        </linearGradient>
        <radialGradient id="bf-sheen" cx="0.34" cy="0.26" r="0.8">
          <stop offset="0" stopColor="#fff" stopOpacity="0.42" />
          <stop offset="0.55" stopColor="#fff" stopOpacity="0" />
        </radialGradient>
        <radialGradient id="bf-floor" cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#24382e" stopOpacity="0.22" />
          <stop offset="1" stopColor="#24382e" stopOpacity="0" />
        </radialGradient>
        <radialGradient id="bf-disc" cx="0.5" cy="0.4" r="0.6">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset="1" stopColor="#e3e8e6" />
        </radialGradient>
        {GRAINS.map((a) => (
          <pattern key={a} id={`bf-grain-${a}`} width="3.2" height="12" patternUnits="userSpaceOnUse" patternTransform={`rotate(${a})`}>
            <path d="M0.8,0 L0.8,12" stroke="#ffd2c4" strokeWidth="0.7" opacity="0.5" />
            <path d="M2.4,0 L2.4,12" stroke="#5c120e" strokeWidth="0.6" opacity="0.35" />
          </pattern>
        ))}
        <filter id="bf-depth" x="-20%" y="-10%" width="140%" height="120%">
          <feDropShadow dx="3" dy="6" stdDeviation="6" floodColor="#3a120e" floodOpacity="0.28" />
        </filter>
      </defs>

      <ellipse cx="180" cy="694" rx="150" ry="22" fill="url(#bf-disc)" stroke="#dfe5e2" />
      <ellipse cx="180" cy="690" rx="96" ry="12" fill="url(#bf-floor)" />

      {/* the grooves between muscles: every shape drawn wide and dark underneath */}
      <g filter="url(#bf-depth)">
        {list.map((c) => (
          <Shapes key={`g-${c.key}`} part={c.part} mirror={c.mirror} both={c.both}
            render={(d, i) => <path key={i} d={d} fill="#4a110d" stroke="#4a110d" strokeWidth="3" strokeLinejoin="round" />} />
        ))}
      </g>

      {list.map((c) => {
        const state = vitalState.get(c.region);
        const cls = [
          "region", canMark && "can-mark", selected === c.region && "selected", linked.has(c.region) && "linked",
          byRegion.has(c.region) && "marked", state === "crit" && "vital-crit", state === "warn" && "vital-warn",
        ].filter(Boolean).join(" ");
        const fill = c.part.tone === "tendon" ? "url(#bf-tendon)" : "url(#bf-muscle)";
        const n = byRegion.get(c.region)?.length ?? 0;
        return (
          <g
            key={c.key} className={cls} data-region={c.region}
            role={canMark ? "button" : undefined} tabIndex={canMark ? 0 : undefined}
            aria-label={`${REGION_LABEL[c.region]}${n ? `, ${n} mark${n > 1 ? "s" : ""}` : ""}`}
            onClick={canMark ? () => onSelect(c.region) : undefined} onKeyDown={key(c.region)}
          >
            <title>{REGION_LABEL[c.region]}</title>
            <Shapes part={c.part} mirror={c.mirror} both={c.both} render={(d, i) => (
              <g key={i}>
                <path d={d} fill={fill} />
                {c.part.tone !== "tendon" && <path d={d} fill={`url(#bf-grain-${c.part.grain ?? 4})`} />}
                <path d={d} fill="url(#bf-sheen)" />
              </g>
            )} />
            {c.part.fibers && (
              <Shapes part={{ ...c.part, d: c.part.fibers }} mirror={c.mirror} both={c.both}
                render={(d, i) => <path key={i} d={d} fill="none" stroke="#fbe3d8" strokeOpacity="0.6" strokeWidth="1.2" strokeLinecap="round" />} />
            )}
            {c.part.creases && (
              <Shapes part={{ ...c.part, d: c.part.creases }} mirror={c.mirror} both={c.both}
                render={(d, i) => <path key={i} d={d} fill="none" stroke="#4a110d" strokeOpacity="0.6" strokeWidth="1.2" strokeLinecap="round" />} />
            )}
            <Shapes part={c.part} mirror={c.mirror} both={c.both} render={(d, i) => <path key={i} className="hl" d={d} />} />
          </g>
        );
      })}

      {view === "front" && (
        <g pointerEvents="none" aria-hidden="true">
          {/* cream fascia over the top of the skull, ears */}
          <path d="M152,42 C155,20 205,20 208,42 C196,33 164,33 152,42 Z" fill="#f6e7d6" opacity="0.92" />
          <path d="M148,58 C143,58 143,74 149,76 Z M212,58 C217,58 217,74 211,76 Z" fill="#c4574a" stroke="#4a110d" strokeWidth="0.8" />
          {/* face: brows, eyes, nose, mouth, jaw line */}
          <path d="M161,60 C166,57 172,57 176,60 M184,60 C188,57 194,57 199,60" fill="none" stroke="#4a110d" strokeWidth="1.1" strokeLinecap="round" opacity="0.7" />
          <path d="M162,66 C166,62.5 172,62.5 176,66 C172,69 166,69 162,66 Z" fill="#fdf8f2" stroke="#4a110d" strokeWidth="0.8" />
          <path d="M184,66 C188,62.5 194,62.5 198,66 C194,69 188,69 184,66 Z" fill="#fdf8f2" stroke="#4a110d" strokeWidth="0.8" />
          <circle cx="169" cy="65.8" r="2" fill="#2a1a14" />
          <circle cx="191" cy="65.8" r="2" fill="#2a1a14" />
          <path d="M180,67 C178.5,75 176.5,80 175,83 C178,85.5 182,85.5 185,83 C183.5,80 181.5,75 180,67 Z" fill="#f0dcc8" stroke="#8f3a2d" strokeWidth="0.7" />
          <path d="M171,91 C176,89 184,89 189,91 C184,95 176,95 171,91 Z" fill="#8a1f1a" stroke="#4a110d" strokeWidth="0.6" />
          <path d="M158,80 C162,92 170,100 180,103 C190,100 198,92 202,80" fill="none" stroke="#4a110d" strokeWidth="0.9" opacity="0.45" />
          {/* cream tendons and fascia: collar bones, breast bone, the line down the abdomen and its bands */}
          <g fill="none" stroke="#f6e7d6" strokeLinecap="round" opacity="0.95">
            <path d="M176,144 C160,140 142,143 124,150" strokeWidth="3.2" />
            <path d="M184,144 C200,140 218,143 236,150" strokeWidth="3.2" />
            <path d="M180,146 L180,218" strokeWidth="5" />
            <path d="M180,218 L180,372" strokeWidth="2.6" />
            <path d="M159,250 L201,250 M158,282 L202,282 M160,316 L200,316" strokeWidth="2.2" />
            
          </g>
          {/* tendon bands at the wrists and ankles, and the long tendons of the thigh and shin */}
          <g fill="none" stroke="#f6e7d6" strokeLinecap="round" opacity="0.85">
            <path d="M70,364 L90,366 M290,364 L270,366" strokeWidth="4" />
            <path d="M149,640 L171,640 M211,640 L189,640" strokeWidth="4.5" />
            <path d="M132,330 C128,380 134,440 147,486 M228,330 C232,380 226,440 213,486" strokeWidth="2.4" opacity="0.75" />
            <path d="M162,520 C162,560 161,600 160,636 M198,520 C198,560 199,600 200,636" strokeWidth="2.4" opacity="0.8" />
          </g>
        </g>
      )}
      {view === "back" && (
        <g pointerEvents="none" aria-hidden="true">
          <path d="M180,134 L180,312" stroke="#f6e7d6" strokeWidth="3.5" strokeLinecap="round" opacity="0.9" />
          <path d="M70,364 L90,366 M290,364 L270,366 M149,640 L171,640 M211,640 L189,640" stroke="#f6e7d6" strokeWidth="4" strokeLinecap="round" opacity="0.85" />
        </g>
      )}

      <Pins pins={pins} scale={1} onPickMark={onPickMark} onHoverMark={onHoverMark} />
    </svg>
  );
}
