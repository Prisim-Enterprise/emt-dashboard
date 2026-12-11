import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { actorLabel, clock } from "../format";
import type { ChatMessage, Me } from "../types";

const OUTCOME_LABEL: Record<string, string> = { ANSWERED: "answered", NO_ANSWER: "no answer", BUSY: "busy", VOICEMAIL: "voicemail" };
const ROLE_LABEL: Record<string, string> = {
  ADMIN: "Admin", DISPATCH: "Dispatch", OPERATIONS: "Operations", DOCTOR: "Doctor", AUDITOR: "Auditor", RESPONDER: "Responder", HOSPITAL: "Hospital",
};

interface Props {
  user: Me;
  caseId: number;
  /** The newest chat message pushed over the live feed (any case). */
  lastChat: ChatMessage | null;
  canCall: boolean;
  onError: (msg: string) => void;
  /** Tells the shell this thread is on screen, so messages arriving now are not counted as unread. */
  onVisible: (visible: boolean) => void;
}

/** The case's chat thread: messages in order, a message box and "Log a call". Messages cannot be edited or deleted. */
export function ChatPanel({ user, caseId, lastChat, canCall, onError, onVisible }: Props) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [canPost, setCanPost] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [calling, setCalling] = useState(false);
  const [call, setCall] = useState({ who: "", outcome: "ANSWERED", note: "" });
  const end = useRef<HTMLDivElement>(null);

  const add = (m: ChatMessage) => setMessages((prev) => (prev.some((x) => x.id === m.id) ? prev : [...prev, m].sort((a, b) => a.id - b.id)));

  useEffect(() => {
    let on = true;
    onVisible(true);
    api.chat(caseId).then((t) => {
      if (!on) return;
      setMessages(t.messages);
      setCanPost(t.can_post);
      setLoaded(true);
      api.chatRead(caseId).catch(() => undefined); // opening the thread marks it read
    }).catch((e) => onError((e as Error).message));
    return () => { on = false; onVisible(false); };
  }, [caseId]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (lastChat && lastChat.case_id === caseId && loaded) {
      add(lastChat);
      if (lastChat.sender_actor !== user.actor) api.chatRead(caseId).catch(() => undefined);
    }
  }, [lastChat]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [messages.length]);

  async function send() {
    if (!text.trim()) return;
    setBusy(true);
    try {
      add(await api.chatPost(caseId, text.trim()));
      setText("");
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function logCall() {
    setBusy(true);
    try {
      add(await api.chatCall(caseId, { who: call.who.trim(), outcome: call.outcome, note: call.note.trim() || undefined }));
      setCall({ who: "", outcome: "ANSWERED", note: "" });
      setCalling(false);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="chat">
      <div className="chat-thread">
        {!loaded && <p className="muted small">Loading…</p>}
        {loaded && messages.length === 0 && <p className="muted small">No messages yet.</p>}
        {messages.map((m) => (
          <div key={m.id} className={`chat-msg ${m.kind === "CALL" ? "is-call" : ""} ${m.sender_actor === user.actor ? "mine" : ""}`}>
            <div className="small muted">
              <b>{m.sender_name}</b> · {ROLE_LABEL[m.sender_role] ?? m.sender_role} · {clock(m.at)}
            </div>
            {m.kind === "CALL" ? (
              <div className="small">
                📞 Called <b>{m.call_with}</b>: {OUTCOME_LABEL[m.call_outcome ?? ""] ?? m.call_outcome}
                {m.text && <> · {m.text}</>}
              </div>
            ) : (
              <div className="chat-text">{m.text}</div>
            )}
          </div>
        ))}
        <div ref={end} />
      </div>

      {loaded && !canPost && <p className="muted small readonly-note">Read only: {user.role === "AUDITOR" ? "the auditor can read this thread but not post." : "you can't post in this thread now."}</p>}

      {canPost && (
        <div className="chat-form">
          <textarea
            rows={2} maxLength={1000} placeholder="Message to the team on this case" value={text} onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); void send(); } }}
          />
          <div className="btns">
            <button className="primary" disabled={busy || !text.trim()} onClick={() => void send()}>Send</button>
            {canCall && !calling && <button disabled={busy} onClick={() => setCalling(true)}>Log a call</button>}
          </div>
          {calling && (
            <div className="call-form">
              <div className="small muted">Record a call made outside the system (nothing is dialled from here).</div>
              <label className="small">Who was called<input value={call.who} maxLength={120} onChange={(e) => setCall((p) => ({ ...p, who: e.target.value }))} /></label>
              <label className="small">Outcome
                <select value={call.outcome} onChange={(e) => setCall((p) => ({ ...p, outcome: e.target.value }))}>
                  {Object.entries(OUTCOME_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                </select>
              </label>
              <label className="small">Short note<input value={call.note} maxLength={500} onChange={(e) => setCall((p) => ({ ...p, note: e.target.value }))} /></label>
              <div className="btns">
                <button className="primary" disabled={busy || !call.who.trim()} onClick={() => void logCall()}>Save call note</button>
                <button onClick={() => setCalling(false)}>Cancel</button>
              </div>
            </div>
          )}
        </div>
      )}
      <p className="muted small">{actorLabel(user.actor)} · messages are kept as written and cannot be edited or deleted.</p>
    </section>
  );
}
