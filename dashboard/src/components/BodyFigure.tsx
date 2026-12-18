import type { KeyboardEvent, ReactNode } from "react";
import { FINDING_LABEL, REGION_LABEL, URGENT_FINDINGS } from "../body";
import type { BodyMark, BodyRegion } from "../types";

/**
 * The patient's body figure: an X-ray style illustration drawn for this dashboard (a dark body with the skeleton
 * showing through, front and back),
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
  fibers?: string[];
}

const PARTS: Part[] = [
  { key: "head", center: { front: "HEAD", back: "HEAD" }, whole: true, anchor: [180, 30], anchorBack: [180, 50],
    d: ["M180,16 C205,16 218,37 218,62 C218,85 209,101 196,109 C189,113 171,113 164,109 C151,101 142,85 142,62 C142,37 155,16 180,16 Z"] },
  { key: "face", center: { front: "FACE" }, whole: true, anchor: [180, 86],
    d: ["M180,48 C197,48 206,61 206,76 C206,93 195,105 180,107 C165,105 154,93 154,76 C154,61 163,48 180,48 Z"],
    fibers: ["M168,60 C174,66 186,66 192,60", "M172,96 C176,99 184,99 188,96"] },
  { key: "neck", center: { front: "NECK", back: "NECK" }, whole: true, anchor: [180, 122],
    d: ["M165,104 C167,116 165,126 158,135 L202,135 C195,126 193,116 195,104 C188,111 172,111 165,104 Z"],
    fibers: ["M170,110 C172,120 176,128 180,134", "M190,110 C188,120 184,128 180,134"] },
  { key: "traps", sided: { front: ["SHOULDER_R", "SHOULDER_L"] }, anchor: [140, 142],
    d: ["M163,128 C149,134 131,140 118,148 C130,153 146,153 157,149 C165,143 169,137 171,132 Z"] },
  { key: "deltoid", sided: { front: ["SHOULDER_R", "SHOULDER_L"], back: ["SHOULDER_L", "SHOULDER_R"] }, anchor: [110, 172],
    d: ["M117,148 C101,152 91,171 93,199 C99,209 110,211 116,205 C120,187 126,171 139,157 C132,152 124,150 117,148 Z"],
    fibers: ["M112,158 C106,172 104,186 106,200", "M124,160 C116,174 112,188 112,202"] },
  { key: "chest", sided: { front: ["CHEST_R", "CHEST_L"] }, anchor: [156, 182],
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
  { key: "pelvis", center: { front: "PELVIS" }, anchor: [180, 356],
    d: ["M139,299 C135,321 143,345 159,361 C167,369 174,377 180,383 L180,362 C168,354 160,340 157,320 C150,314 144,307 139,299 Z"] },
  { key: "upper-back", center: { back: "UPPER_BACK" }, anchor: [180, 196],
    d: ["M178,132 C160,134 136,142 120,150 C126,176 132,206 140,236 C152,250 166,256 178,258 Z"],
    fibers: ["M174,146 C160,160 146,178 136,200", "M174,180 C162,196 152,214 142,230", "M170,140 C150,146 136,150 126,156"] },
  { key: "lower-back", center: { back: "LOWER_BACK" }, anchor: [180, 284],
    d: ["M140,240 C136,262 138,286 144,302 C156,308 168,310 178,310 L178,262 C166,260 152,254 140,240 Z"],
    fibers: ["M150,262 C156,276 162,290 170,302"] },
  { key: "glutes", center: { back: "PELVIS" }, anchor: [180, 344],
    d: ["M144,306 C136,324 140,350 156,366 C166,374 174,378 180,378 L180,312 C168,312 156,310 144,306 Z"] },
  { key: "upper-arm", sided: { front: ["UPPER_ARM_R", "UPPER_ARM_L"], back: ["UPPER_ARM_L", "UPPER_ARM_R"] }, anchor: [99, 244],
    d: ["M93,203 C85,224 81,251 83,279 C89,287 102,287 108,279 C112,255 116,228 116,209 C110,213 99,211 93,203 Z"],
    fibers: ["M100,215 C96,236 94,256 95,276", "M108,220 C106,240 104,258 104,276"] },
  { key: "forearm", sided: { front: ["FOREARM_R", "FOREARM_L"], back: ["FOREARM_L", "FOREARM_R"] }, anchor: [87, 326],
    d: ["M83,285 C77,307 71,335 69,363 C75,371 86,371 90,365 C96,339 104,313 108,285 C100,291 89,291 83,285 Z"],
    fibers: ["M96,296 C90,318 84,338 80,360"] },
  { key: "hand", sided: { front: ["HAND_R", "HAND_L"], back: ["HAND_L", "HAND_R"] }, anchor: [74, 398], tone: "tendon",
    d: ["M69,367 C61,379 57,397 61,415 C65,425 78,425 82,415 C86,399 90,383 90,369 C84,373 75,373 69,367 Z"],
    fibers: ["M66,402 L64,417", "M72,404 L71,420", "M78,403 L78,418"] },
  { key: "thigh", sided: { front: ["THIGH_R", "THIGH_L"], back: ["THIGH_L", "THIGH_R"] }, anchor: [160, 432],
    d: ["M146,364 C138,400 138,444 146,486 C152,498 170,500 176,490 C180,454 180,416 178,390 C168,382 156,374 146,364 Z"],
    fibers: ["M156,384 C152,420 152,452 158,484", "M168,392 C168,430 168,460 166,488"] },
  { key: "knee", sided: { front: ["KNEE_R", "KNEE_L"], back: ["KNEE_L", "KNEE_R"] }, anchor: [162, 502], tone: "tendon",
    d: ["M146,502 C146,494 154,488 162,488 C170,488 178,494 178,502 C178,510 170,516 162,516 C154,516 146,510 146,502 Z"] },
  { key: "lower-leg", sided: { front: ["LOWER_LEG_R", "LOWER_LEG_L"], back: ["LOWER_LEG_L", "LOWER_LEG_R"] }, anchor: [160, 578],
    d: ["M147,520 C138,554 140,596 150,636 C156,646 166,646 170,636 C175,598 177,558 175,522 C166,526 154,526 147,520 Z"],
    fibers: ["M152,536 C146,566 148,598 154,626", "M166,540 C168,572 166,604 163,630"] },
  { key: "foot", sided: { front: ["FOOT_R", "FOOT_L"], back: ["FOOT_L", "FOOT_R"] }, anchor: [152, 668], tone: "tendon",
    d: ["M150,642 C146,656 136,668 130,680 C136,690 160,690 172,682 C174,668 172,654 170,642 C164,646 156,646 150,642 Z"] },
];

const MIRROR = `translate(${W} 0) scale(-1 1)`;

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

/** Where a region's pin goes on this view (the first copy that draws it). */
export function regionAnchor(view: BodyView, region: BodyRegion): [number, number] | null {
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

/** The bones seen through the body, as on an X-ray. Decoration only: it takes no clicks, the areas underneath do.
 *  The viewer's left half is drawn and mirrored; the skull and spine are drawn whole. */
function Skeleton({ view }: { view: BodyView }) {
  const ribs = [136, 133, 131, 130, 131, 133, 137, 142].map((x, i) => {
    const y = 156 + i * 9;
    return <path key={i} d={`M177,${y} C162,${y - 6} 144,${y - 2} ${x},${y + 10}`} strokeWidth="2.6" />;
  });
  const half = (
    <>
      <path d="M176,143 C160,139 140,144 122,153" strokeWidth="4" />
      {ribs}
      {view === "back" && <path d="M152,158 L127,167 L141,208 Z" strokeWidth="2.6" fill="#eaf4f0" fillOpacity="0.12" />}
      <path d="M178,304 C164,295 146,300 140,316 C140,333 152,345 166,349 C172,353 176,360 178,369" strokeWidth="4.5" fill="#eaf4f0" fillOpacity="0.1" />
      <circle cx="113" cy="161" r="6" fill="#eaf4f0" stroke="none" />
      <path d="M112,163 L97,275" strokeWidth="6.5" />
      <circle cx="97" cy="281" r="5.5" fill="#eaf4f0" stroke="none" />
      <path d="M92,290 L74,361" strokeWidth="3.6" />
      <path d="M103,290 L86,363" strokeWidth="3.6" />
      <circle cx="78" cy="374" r="5.5" fill="#eaf4f0" stroke="none" />
      <path d="M71,383 L64,414 M76,385 L71,419 M81,385 L78,417 M85,382 L85,408" strokeWidth="2.2" />
      <circle cx="152" cy="366" r="7" fill="#eaf4f0" stroke="none" />
      <path d="M154,369 L161,487" strokeWidth="7.5" />
      <circle cx="162" cy="502" r="7.5" fill="#eaf4f0" fillOpacity="0.85" stroke="none" />
      <path d="M158,518 L158,634" strokeWidth="6.5" />
      <path d="M169,523 L167,632" strokeWidth="3" />
      <circle cx="160" cy="646" r="5" fill="#eaf4f0" stroke="none" />
      <path d="M156,652 L140,678 M160,654 L150,682 M164,654 L160,683" strokeWidth="2.6" />
    </>
  );
  return (
    <g className="skeleton" pointerEvents="none" aria-hidden="true" fill="none" stroke="#eaf4f0" strokeLinecap="round" strokeLinejoin="round" filter="url(#bf-glow)">
      <path d="M180,112 L180,300" strokeWidth="9" strokeDasharray="6.5 3" strokeLinecap="butt" opacity={view === "front" ? 0.55 : 1} />
      <path d="M180,300 L180,332" strokeWidth="11" strokeLinecap="butt" opacity="0.8" />
      {view === "front" && <path d="M180,150 L180,206" strokeWidth="6" />}
      <path d="M180,20 C203,20 214,40 214,62 C214,80 206,92 198,98 L196,107 C190,112 170,112 164,107 L162,98 C154,92 146,80 146,62 C146,40 157,20 180,20 Z"
        strokeWidth="3" fill="#eaf4f0" fillOpacity="0.16" />
      {view === "front" && (
        <g stroke="none" fill="#0b1211" fillOpacity="0.85">
          <ellipse cx="168" cy="70" rx="7.5" ry="6.5" />
          <ellipse cx="192" cy="70" rx="7.5" ry="6.5" />
          <path d="M180,79 L175.5,90 L184.5,90 Z" />
        </g>
      )}
      {view === "front" && <path d="M168,100 L192,100" strokeWidth="5" strokeDasharray="2.2 1.6" strokeLinecap="butt" />}
      {half}
      <g transform={MIRROR}>{half}</g>
    </g>
  );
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
}

export function BodyFigure({ view, marks, canMark, selected, onSelect, linked, vitalState, activeMark, onHoverMark }: Props) {
  const list = copies(view);
  const byRegion = new Map<BodyRegion, BodyMark[]>();
  for (const m of marks) byRegion.set(m.region, [...(byRegion.get(m.region) ?? []), m]);

  const key = (r: BodyRegion) => (e: KeyboardEvent) => {
    if (canMark && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onSelect(r); }
  };

  // One pin per marked region visible on this view, with a label pill on the outer side.
  const pins = [...byRegion.entries()].flatMap(([region, ms]) => {
    const at = list.find((c) => c.region === region)?.anchor;
    if (!at) return [];
    const urgent = ms.some((m) => URGENT_FINDINGS.includes(m.finding));
    const text = `${FINDING_LABEL[ms[0].finding]}${ms.length > 1 ? ` +${ms.length - 1}` : ""}`;
    const w = text.length * 6.3 + 26;
    const right = at[0] >= W / 2;
    const lx = right ? at[0] + 16 : at[0] - 16 - w;
    const active = ms.some((m) => m.id === activeMark);
    return [{ region, at, urgent, text, w, lx, active, ids: ms.map((m) => m.id) }];
  });

  return (
    <svg viewBox="0 0 360 720" className="body-svg" role="group" aria-label={`Patient body figure, ${view} view`}>
      <defs>
        <linearGradient id="bf-muscle" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#6c817a" />
          <stop offset="0.35" stopColor="#3d504a" />
          <stop offset="0.72" stopColor="#222f2b" />
          <stop offset="1" stopColor="#121a18" />
        </linearGradient>
        <linearGradient id="bf-tendon" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#7d918a" />
          <stop offset="0.5" stopColor="#4a5d57" />
          <stop offset="1" stopColor="#27342f" />
        </linearGradient>
        <radialGradient id="bf-sheen" cx="0.34" cy="0.26" r="0.8">
          <stop offset="0" stopColor="#fff" stopOpacity="0.26" />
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
        <filter id="bf-depth" x="-20%" y="-10%" width="140%" height="120%">
          <feDropShadow dx="3" dy="6" stdDeviation="6" floodColor="#0d1a16" floodOpacity="0.32" />
        </filter>
        <filter id="bf-glow" x="-30%" y="-10%" width="160%" height="120%">
          <feGaussianBlur stdDeviation="2.2" result="b" />
          <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
        </filter>
      </defs>

      <ellipse cx="180" cy="694" rx="150" ry="22" fill="url(#bf-disc)" stroke="#dfe5e2" />
      <ellipse cx="180" cy="690" rx="96" ry="12" fill="url(#bf-floor)" />

      {/* the grooves between muscles: every shape drawn wide and dark underneath */}
      <g filter="url(#bf-depth)">
        {list.map((c) => (
          <Shapes key={`g-${c.key}`} part={c.part} mirror={c.mirror} both={c.both}
            render={(d, i) => <path key={i} d={d} fill="#0a100f" stroke="#0a100f" strokeWidth="4.5" strokeLinejoin="round" />} />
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
                <path d={d} fill="url(#bf-sheen)" />
              </g>
            )} />
            {c.part.fibers && (
              <Shapes part={{ ...c.part, d: c.part.fibers }} mirror={c.mirror} both={c.both}
                render={(d, i) => <path key={i} d={d} fill="none" stroke="#cfe2db" strokeOpacity="0.14" strokeWidth="1.1" strokeLinecap="round" />} />
            )}
            <Shapes part={c.part} mirror={c.mirror} both={c.both} render={(d, i) => <path key={i} className="hl" d={d} />} />
          </g>
        );
      })}

      <Skeleton view={view} />

      {pins.map((p) => (
        <g key={p.region} className={`pin ${p.urgent ? "crit" : ""} ${p.active ? "active" : ""}`}
          onMouseEnter={() => onHoverMark(p.ids[0])} onMouseLeave={() => onHoverMark(null)}>
          <line x1={p.at[0]} y1={p.at[1]} x2={p.lx + (p.at[0] >= W / 2 ? 0 : p.w)} y2={p.at[1]} stroke="#ffffff" strokeWidth="1.5" />
          <circle className="pin-ring" cx={p.at[0]} cy={p.at[1]} r="8" />
          <circle className="pin-core" cx={p.at[0]} cy={p.at[1]} r="3.5" />
          <g className="pin-label" transform={`translate(${p.lx} ${p.at[1] - 12})`}>
            <rect width={p.w} height="24" rx="12" />
            <circle className="dotc" cx="13" cy="12" r="3.5" />
            <text x="22" y="16">{p.text}</text>
          </g>
        </g>
      ))}
    </svg>
  );
}
