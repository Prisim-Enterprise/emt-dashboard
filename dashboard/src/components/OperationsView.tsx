import { Icon } from "./icons";
import { useEffect, useState } from "react";
import { api, http } from "../api";
import { can } from "../auth";
import type { Live } from "../useLive";
import { useNow } from "../useLive";
import type { AlertItem, Case, Me, Ward } from "../types";
import { CaseDetail } from "./CaseDetail";
import { CaseQueue } from "./CaseQueue";
import { MapView } from "./MapView";
import { NewCallDialog } from "./NewCallDialog";
import { OverviewView } from "./OverviewView";
import { KpiBar } from "./TopBar";
import { href, setOpsMode } from "../router";



/** Operations: the overview first (#/ops), the queue and live map (#/ops/map), and an opened request (#/ops/<id>) beside
 *  the map. The live data comes from the shell, so it survives view changes. */
interface Props {
  user: Me;
  live: Live;
  notify: (msg: string) => void;
  /** The selected case lives in the shell, so an alert anywhere can open it. */
  selectedId: number | null;
  /** The queue and live map instead of the overview. */
  mapOpen: boolean;
  onSelect: (id: number | null) => void;
  canAck: boolean;
  onAck: (id: number) => Promise<void>;
}

export function OperationsView({ user, live, notify, selectedId, mapOpen, onSelect: setSelectedId, canAck, onAck }: Props) {
  const now = useNow();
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

  // A case that is no longer active (merged, closed) is not in the live set: fetch it so links to it still open.
  const [fetched, setFetched] = useState<Case | null>(null);
  const inLive = selectedId != null && live.cases.has(selectedId);
  useEffect(() => {
    if (selectedId == null || inLive) { setFetched(null); return; }
    let on = true;
    api.case(selectedId).then((c) => on && setFetched(c)).catch((e) => { if (on) { notify((e as Error).message); setSelectedId(null); } });
    return () => { on = false; };
  }, [selectedId, inLive]); // eslint-disable-line react-hooks/exhaustive-deps
  const selected = selectedId != null ? live.cases.get(selectedId) ?? (fetched?.id === selectedId ? fetched : null) : null;
  const alertsByCase = new Map<number, AlertItem[]>();
  for (const a of live.alerts.values()) {
    if (a.case_id != null) alertsByCase.set(a.case_id, [...(alertsByCase.get(a.case_id) ?? []), a]);
  }

  const overview = selectedId == null && !mapOpen;
  useEffect(() => { if (selectedId == null) setOpsMode(mapOpen ? "map" : ""); }, [selectedId, mapOpen]);
  const openMap = () => { window.location.hash = href("ops", "map"); };

  if (overview) {
    return (
      <>
        <OverviewView
          user={user} live={live} now={now} onOpen={(id) => setSelectedId(id)} onMap={openMap}
          onNewCall={canCall ? () => { setPicking(true); openMap(); } : undefined}
        />
        {callPoint && (
          <NewCallDialog
            point={callPoint} canTriage={canTriage} onCancel={() => setCallPoint(null)}
            onCreated={(c) => { setCallPoint(null); setSelectedId(c.id); }} onError={notify}
            onAttached={(c) => { setCallPoint(null); setSelectedId(c.id); notify(`Caller added to ${c.code}`); }}
          />
        )}
      </>
    );
  }

  return (
    <>
      <KpiBar stats={live.stats} onNewCall={canCall ? () => { setPicking(true); if (selectedId != null) openMap(); } : undefined} />
      {/* An opened request takes the page: the queue steps aside, the map stays beside it. */}
      <div className={selected ? "main request-open" : "main"}>
        <CaseQueue
          cases={[...live.cases.values()]} cancelled={[...live.cancelled.values()]} areas={live.areas} selectedId={selectedId} onSelect={setSelectedId} now={now} actionable={canTriage} alertsByCase={alertsByCase} guidanceDesk={user.role === "DOCTOR"} unreadByCase={live.unread}
          ambulances={[...live.responders.values()].filter((r) => r.type === "AMBULANCE")}
        />
        <div className="map-wrap">
          {selected ? (
            <button className="back-all" onClick={() => setSelectedId(null)}><Icon name="back" size={15} /> All requests</button>
          ) : (
            <a className="back-overview" href={href("ops")}><Icon name="back" size={15} /> Overview</a>
          )}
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
            alerts={alertsByCase.get(selected.id) ?? []} alertsVersion={live.alerts} canAck={canAck} onAck={onAck}
            onError={notify} onClose={() => setSelectedId(null)} onOpenCase={setSelectedId}
            unread={live.unread.get(selected.id) ?? 0} lastChat={live.lastChat} onChatVisible={(v) => live.setChatVisible(selected.id, v)}
          />
        ) : (
          <aside className="detail empty">
            <span className="empty-ico round" aria-hidden><Icon name="pin" size={30} stroke={1.6} /></span>
            <p className="empty-title">Select a case from the queue or the map.</p>
            {canCall && (
              <p className="muted empty-hint">
                <span className="hint-ico" aria-hidden><Icon name="phone" size={16} /></span>
                <span>Phone call? Use <b>+ New call</b> to log it and place the caller on the map.</span>
              </p>
            )}
          </aside>
        )}
      </div>
      {callPoint && (
        <NewCallDialog
          point={callPoint} canTriage={canTriage} onCancel={() => setCallPoint(null)}
          onCreated={(c) => { setCallPoint(null); setSelectedId(c.id); }} onError={notify}
          onAttached={(c) => { setCallPoint(null); setSelectedId(c.id); notify(`Caller added to ${c.code}`); }}
        />
      )}
    </>
  );
}
