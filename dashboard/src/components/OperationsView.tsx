import { useEffect, useState } from "react";
import { http } from "../api";
import { can } from "../auth";
import type { Live } from "../useLive";
import { useNow } from "../useLive";
import type { Me, Ward } from "../types";
import { CaseDetail } from "./CaseDetail";
import { CaseQueue } from "./CaseQueue";
import { MapView } from "./MapView";
import { NewCallDialog } from "./NewCallDialog";
import { KpiBar } from "./TopBar";



/** Today's dispatch screen: queue, map, case detail. The live data comes from the shell, so it survives view changes. */
export function OperationsView({ user, live, notify }: { user: Me; live: Live; notify: (msg: string) => void }) {
  const now = useNow();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [picking, setPicking] = useState(false);
  const [callPoint, setCallPoint] = useState<{ lat: number; lng: number } | null>(null);
  const [showWards, setShowWards] = useState(false);
  const [wards, setWards] = useState<Ward[]>([]);

  // What this user may do comes from /api/me; the backend still enforces it on every request.
  const canCall = can(user, "cases.create_call");
  const canTriage = can(user, "cases.triage");
  const canWards = can(user, "master.view");

  // Ward outlines are loaded only when the layer is switched on, and again when an admin edits wards.
  useEffect(() => {
    if (!showWards || !canWards) return;
    let on = true;
    http.get<Ward[]>("/wards").then((w) => on && setWards(w)).catch(() => on && setWards([]));
    return () => { on = false; };
  }, [showWards, canWards, live.configVersion]);

  const selected = selectedId != null ? live.cases.get(selectedId) ?? null : null;

  return (
    <>
      <KpiBar stats={live.stats} onNewCall={canCall ? () => { setPicking(true); setSelectedId(null); } : undefined} />
      <div className="main">
        <CaseQueue
          cases={[...live.cases.values()]} areas={live.areas} selectedId={selectedId} onSelect={setSelectedId} now={now} actionable={canTriage}
        />
        <div className="map-wrap">
          {picking && (
            <div className="pick-banner">
              Click the caller's location on the map
              <button onClick={() => setPicking(false)}>Cancel</button>
            </div>
          )}
          {canWards && (
            <label className="layer-toggle">
              <input type="checkbox" checked={showWards} onChange={(e) => setShowWards(e.target.checked)} /> Ward boundaries
            </label>
          )}
          <MapView
            cases={[...live.cases.values()]} responders={[...live.responders.values()]} hospitals={live.hospitals} areas={live.areas}
            wards={showWards ? wards : []} selected={selected} picking={picking} pulse={canTriage}
            onPick={(p) => { setPicking(false); setCallPoint(p); }} onSelect={setSelectedId}
          />
        </div>
        {selected ? (
          <CaseDetail
            key={selected.id} user={user} summary={selected} lastUpdate={live.lastCaseUpdate} hospitals={live.hospitals} now={now}
            onError={notify} onClose={() => setSelectedId(null)}
          />
        ) : (
          <aside className="detail empty">
            <p>Select a case from the queue or the map.</p>
            {canCall && <p className="muted">Phone call? Use <b>+ New call</b> to log it and place the caller on the map.</p>}
          </aside>
        )}
      </div>
      {callPoint && (
        <NewCallDialog
          point={callPoint} canTriage={canTriage} onCancel={() => setCallPoint(null)}
          onCreated={(c) => { setCallPoint(null); setSelectedId(c.id); }} onError={notify}
        />
      )}
    </>
  );
}
