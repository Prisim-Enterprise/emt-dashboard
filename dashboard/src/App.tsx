import { useCallback, useState } from "react";
import { can, logout } from "./auth";
import { CaseDetail } from "./components/CaseDetail";
import { CaseQueue } from "./components/CaseQueue";
import { MapView } from "./components/MapView";
import { NewCallDialog } from "./components/NewCallDialog";
import { TopBar } from "./components/TopBar";
import type { Me } from "./types";
import { useLive, useNow } from "./useLive";

export default function App({ user }: { user: Me }) {
  const live = useLive(user);
  const now = useNow();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [picking, setPicking] = useState(false);
  const [callPoint, setCallPoint] = useState<{ lat: number; lng: number } | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // What this user may do comes from /api/me; the backend still enforces it on every request.
  const canCall = can(user, "cases.create_call");
  const canTriage = can(user, "cases.triage");

  const notify = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((t) => (t === msg ? null : t)), 5000);
  }, []);

  const selected = selectedId != null ? live.cases.get(selectedId) ?? null : null;

  return (
    <div className="app">
      <TopBar
        user={user}
        stats={live.stats}
        connected={live.connected}
        liveError={live.liveError}
        onNewCall={
          canCall
            ? () => {
                setPicking(true);
                setSelectedId(null);
              }
            : undefined
        }
        onLogout={() => logout()}
      />
      {live.liveError && (
        <div className="banner warn" role="status">
          {live.liveError} The page shows what was loaded; reload it to refresh.
        </div>
      )}
      <div className="main">
        <CaseQueue
          cases={[...live.cases.values()]}
          areas={live.areas}
          selectedId={selectedId}
          onSelect={setSelectedId}
          now={now}
          actionable={canTriage}
        />
        <div className="map-wrap">
          {picking && (
            <div className="pick-banner">
              Click the caller's location on the map
              <button onClick={() => setPicking(false)}>Cancel</button>
            </div>
          )}
          <MapView
            cases={[...live.cases.values()]}
            responders={[...live.responders.values()]}
            hospitals={live.hospitals}
            areas={live.areas}
            selected={selected}
            picking={picking}
            pulse={canTriage}
            onPick={(p) => {
              setPicking(false);
              setCallPoint(p);
            }}
            onSelect={setSelectedId}
          />
        </div>
        {selected ? (
          <CaseDetail
            key={selected.id}
            user={user}
            summary={selected}
            lastUpdate={live.lastCaseUpdate}
            hospitals={live.hospitals}
            now={now}
            onError={notify}
            onClose={() => setSelectedId(null)}
          />
        ) : (
          <aside className="detail empty">
            <p>Select a case from the queue or the map.</p>
            {canCall && (
              <p className="muted">
                Phone call? Use <b>+ New call</b> to log it and place the caller on the map.
              </p>
            )}
          </aside>
        )}
      </div>
      {callPoint && (
        <NewCallDialog
          point={callPoint}
          canTriage={canTriage}
          onCancel={() => setCallPoint(null)}
          onCreated={(c) => {
            setCallPoint(null);
            setSelectedId(c.id);
          }}
          onError={notify}
        />
      )}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
