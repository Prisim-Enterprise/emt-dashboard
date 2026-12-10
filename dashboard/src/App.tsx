import { useCallback, useState } from "react";
import { CaseDetail } from "./components/CaseDetail";
import { CaseQueue } from "./components/CaseQueue";
import { MapView } from "./components/MapView";
import { NewCallDialog } from "./components/NewCallDialog";
import { TopBar } from "./components/TopBar";
import { useLive, useNow } from "./useLive";

export default function App() {
  const live = useLive();
  const now = useNow();
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [picking, setPicking] = useState(false);
  const [callPoint, setCallPoint] = useState<{ lat: number; lng: number } | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast((t) => (t === msg ? null : t)), 5000);
  }, []);

  const selected = selectedId != null ? live.cases.get(selectedId) ?? null : null;

  return (
    <div className="app">
      <TopBar
        stats={live.stats}
        connected={live.connected}
        onNewCall={() => {
          setPicking(true);
          setSelectedId(null);
        }}
      />
      <div className="main">
        <CaseQueue
          cases={[...live.cases.values()]}
          areas={live.areas}
          selectedId={selectedId}
          onSelect={setSelectedId}
          now={now}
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
            <p className="muted">
              Phone call? Use <b>+ New call</b> to log it and place the caller on the map.
            </p>
          </aside>
        )}
      </div>
      {callPoint && (
        <NewCallDialog
          point={callPoint}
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
