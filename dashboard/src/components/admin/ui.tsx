import { createPortal } from "react-dom";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent, type ReactNode, type RefObject } from "react";
import { ApiError, blobUrl, http } from "../../api";

// Small building blocks shared by the admin screens.

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose]);
  return createPortal(
    <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label={title}>
      <div className={`modal ${wide ? "wide" : ""}`}>
        <div className="row">
          <h2>{title}</h2>
          <button className="icon" onClick={onClose} aria-label="Close" type="button">✕</button>
        </div>
        {children}
      </div>
    </div>,
    document.body, // outside the frosted panels: a blurred ancestor would trap a fixed pop-up inside itself
  );
}

/** A labelled input with the server's message for that field underneath. */
export function Field({ label, error, hint, children }: { label: string; error?: string; hint?: string; children: ReactNode }) {
  return (
    <label className={`field ${error ? "has-error" : ""}`}>
      <span>{label}</span>
      {children}
      {hint && !error && <span className="hint">{hint}</span>}
      {error && <span className="field-error" role="alert">{error}</span>}
    </label>
  );
}

/** Where a server message belongs: a 422 names its field; for other errors, match the field's name in the text. */
function attach(message: string, names: string[]): string | null {
  const m = message.toLowerCase();
  const hit = names.find((n) => m.includes(n.toLowerCase()) || m.includes(n.toLowerCase().replaceAll("_", " ")));
  return hit ?? null;
}

export interface Submit {
  busy: boolean;
  error: string | null;
  fields: Record<string, string>;
  run: <T>(fn: () => Promise<T>) => Promise<T | undefined>;
  clear: () => void;
}

/** Runs a save and keeps its busy flag and errors: field errors beside their input, the rest in the form. */
export function useSubmit(fieldNames: string[] = []): Submit {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [fields, setFields] = useState<Record<string, string>>({});
  const run = useCallback(
    async <T,>(fn: () => Promise<T>) => {
      setBusy(true);
      setError(null);
      setFields({});
      try {
        return await fn();
      } catch (e) {
        const err = e as ApiError;
        if (err.fields && Object.keys(err.fields).length) setFields(err.fields);
        else {
          const field = attach(err.message, fieldNames);
          if (field) setFields({ [field]: err.message.replace(`${field}: `, "") }); // shown beside the input, so without its name
          else setError(err.message);
        }
        return undefined;
      } finally {
        setBusy(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [fieldNames.join(",")],
  );
  return { busy, error, fields, run, clear: () => { setError(null); setFields({}); } };
}

/**
 * Server errors must never be dropped: after each render, any field error that is not on screen
 * (its input is hidden for this record, or the form has no such field) is returned here so the form can list it.
 */
export function useHiddenErrors<T extends HTMLElement>(submit: Submit): { ref: RefObject<T | null>; hidden: string[] } {
  const ref = useRef<T>(null);
  const [hidden, setHidden] = useState<string[]>([]);
  useLayoutEffect(() => {
    const shown = new Set([...(ref.current?.querySelectorAll(".field-error") ?? [])].map((e) => e.textContent ?? ""));
    const next = Object.entries(submit.fields).filter(([, msg]) => !shown.has(msg)).map(([k, msg]) => `${k.replaceAll("_", " ")}: ${msg}`);
    setHidden((prev) => (prev.join("\n") === next.join("\n") ? prev : next));
  });
  return { ref, hidden };
}

/** The form-level box: the general error plus any field error that has no visible input. */
export function FormErrors({ submit, hidden }: { submit: Submit; hidden: string[] }) {
  const lines = [...(submit.error ? [submit.error] : []), ...hidden];
  if (!lines.length) return null;
  return <div className="login-msg error" role="alert">{lines.map((l) => <div key={l}>{l}</div>)}</div>;
}

export function FormModal({
  title, onClose, onSubmit, submit, children, saveLabel = "Save", wide,
}: {
  title: string; onClose: () => void; onSubmit: () => void; submit: Submit; children: ReactNode; saveLabel?: string; wide?: boolean;
}) {
  const send = (e: FormEvent) => {
    e.preventDefault();
    onSubmit();
  };
  const { ref, hidden } = useHiddenErrors<HTMLFormElement>(submit);
  return (
    <Modal title={title} onClose={onClose} wide={wide}>
      <form className="form" onSubmit={send} ref={ref}>
        {children}
        <FormErrors submit={submit} hidden={hidden} />
        <div className="actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button className="primary" disabled={submit.busy}>{submit.busy ? "Saving…" : saveLabel}</button>
        </div>
      </form>
    </Modal>
  );
}

export function ConfirmDialog({
  title, message, confirmLabel, danger, onConfirm, onCancel, error, busy,
}: {
  title: string; message: ReactNode; confirmLabel: string; danger?: boolean; onConfirm: () => void; onCancel: () => void;
  error?: string | null; busy?: boolean;
}) {
  return (
    <Modal title={title} onClose={onCancel}>
      <div className="form">
        <div>{message}</div>
        {error && <div className="login-msg error" role="alert">{error}</div>}
        <div className="actions">
          <button onClick={onCancel}>Cancel</button>
          <button className={danger ? "crit" : "primary"} disabled={busy} onClick={onConfirm}>{busy ? "Working…" : confirmLabel}</button>
        </div>
      </div>
    </Modal>
  );
}

/** Deactivate / activate with a confirmation. Never deletes. Shows the server's refusal (a busy ambulance, say) in the dialog. */
export function ActiveToggle({
  base, row, noun, onDone, onWarnings,
}: {
  base: string; // e.g. "/admin/hospitals"
  row: { id: number; name?: string; code?: string; active: number | boolean };
  noun: string;
  onDone: () => void;
  onWarnings: (w: string[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const submit = useSubmit();
  const active = !!row.active;
  const label = row.name ?? row.code ?? `#${row.id}`;
  const go = async () => {
    const res = await submit.run(() => http.post<{ warnings?: string[] }>(`${base}/${row.id}/${active ? "deactivate" : "activate"}`));
    if (res) {
      setOpen(false);
      onWarnings(res.warnings ?? []);
      onDone();
    }
  };
  return (
    <>
      <button className={active ? "danger" : ""} onClick={() => { submit.clear(); setOpen(true); }}>{active ? "Deactivate" : "Activate"}</button>
      {open && (
        <ConfirmDialog
          title={`${active ? "Deactivate" : "Activate"} ${noun}`}
          message={
            active ? (
              <>Deactivate <b>{label}</b>? It stops being offered for new work but is never deleted, and old records keep showing it. You can activate it again.</>
            ) : (
              <>Activate <b>{label}</b> again?</>
            )
          }
          confirmLabel={active ? "Deactivate" : "Activate"}
          danger={active}
          busy={submit.busy}
          error={submit.error ?? Object.values(submit.fields)[0] ?? null}
          onConfirm={go}
          onCancel={() => setOpen(false)}
        />
      )}
    </>
  );
}

export function Warnings({ list, onDismiss }: { list: string[]; onDismiss: () => void }) {
  if (!list.length) return null;
  return (
    <div className="banner warn warnings" role="status">
      <div>
        <b>Saved, with a warning:</b>
        <ul>{list.map((w) => <li key={w}>{w}</li>)}</ul>
      </div>
      <button onClick={onDismiss}>Dismiss</button>
    </div>
  );
}

export function Toolbar({
  search, onSearch, showInactive, onShowInactive, children, placeholder = "Search…",
}: {
  search: string; onSearch: (v: string) => void; showInactive: boolean; onShowInactive: (v: boolean) => void; children?: ReactNode; placeholder?: string;
}) {
  return (
    <div className="toolbar">
      <input className="search" type="search" placeholder={placeholder} value={search} onChange={(e) => onSearch(e.target.value)} aria-label="Search" />
      {children}
      <label className="toggle inline">
        <input type="checkbox" checked={showInactive} onChange={(e) => onShowInactive(e.target.checked)} />
        Show inactive
      </label>
    </div>
  );
}

export const StatusPill = ({ active }: { active: number | boolean }) => (
  <span className={`pill ${active ? "on" : "off"}`}>{active ? "Active" : "Inactive"}</span>
);

/** GET a list; `refresh` changes (live "config" messages, saves) make it load again. */
export function useRemote<T>(path: string | null, refresh: unknown = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!path) return;
    let live = true;
    // The server not answering at all (a cold start, a dropped connection) is tried once more before it is shown.
    const load = (again: boolean) => http.get<T>(path)
      .then((d) => { if (live) { setData(d); setError(null); } })
      .catch((e: Error) => {
        if (!live) return;
        const unreachable = e instanceof TypeError;
        if (unreachable && again) window.setTimeout(() => live && load(false), 2000);
        else setError(unreachable ? "Could not reach the server. Check the connection and press Refresh or reload the page." : e.message);
      });
    load(true);
    return () => { live = false; };
  }, [path, refresh, tick]);
  return { data, error, reload: useCallback(() => setTick((t) => t + 1), []) };
}

export const matches = (text: string, query: string) => text.toLowerCase().includes(query.trim().toLowerCase());
export const num = (v: string): number | undefined => (v.trim() === "" || Number.isNaN(Number(v)) ? undefined : Number(v));

/** The photo a person added in their app, fetched with the admin's token from [path]. */
export function ProfilePhoto({ path, name, at }: { path: string; name: string; at: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let made: string | null = null;
    let live = true;
    blobUrl(path)
      .then((u) => { made = u; if (live) setUrl(u); else URL.revokeObjectURL(u); })
      .catch(() => live && setFailed(true));
    return () => { live = false; if (made) URL.revokeObjectURL(made); };
  }, [path]);
  return (
    <div className="profile-photo">
      {url ? <img src={url} alt={`Photo of ${name}`} /> : <div className="muted small">{failed ? "Photo unavailable" : "Loading photo…"}</div>}
      <div className="muted small">Added in the app on {new Date(at).toLocaleString()}</div>
    </div>
  );
}
