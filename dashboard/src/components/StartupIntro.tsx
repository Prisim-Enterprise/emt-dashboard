import { useEffect, useState } from "react";
import logo from "../assets/branding/emt_logo.png";
import mark from "../assets/branding/emt_mark.png";

/** Once per page load: not again after a sign-out or an expired session in the same tab. */
let played = false;

const DURATION_MS = 3600;
const SKIP_FADE_MS = 220;

// The ECG trace, in the 220 x 36 box under the logo (same shape as the customer app's intro).
const ECG = "M0,21.6 L66,21.6 Q74.8,15.1 83.6,21.6 L96.8,21.6 L103.4,29.5 L114.4,0.7 L125.4,34.6 L132,21.6 Q147.4,13.7 162.8,21.6 L220,21.6";

/**
 * Brand intro over the sign-in screen, the same one the customer app plays at start (about 3.6 s): the red-cross mark
 * beats twice with SOS-style ripples, glides into the EMT logo whose letters wipe in, an ECG line is drawn and the
 * tagline appears, then everything fades into the sign-in form.
 *
 * Never in the way: it is shown only to someone who is signed out, a click or any key skips it (the form underneath
 * already has the focus, so typing goes to it), and it is not shown at all when the device asks for less motion.
 * The timings live in styles.css (".intro").
 */
export function StartupIntro() {
  const [visible, setVisible] = useState(() => !played && !window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const [skipping, setSkipping] = useState(false);

  useEffect(() => {
    if (!visible) return;
    played = true;
    const end = window.setTimeout(() => setVisible(false), DURATION_MS);
    const skip = () => setSkipping(true);
    window.addEventListener("keydown", skip);
    return () => {
      window.clearTimeout(end);
      window.removeEventListener("keydown", skip);
    };
  }, [visible]);

  useEffect(() => {
    if (!skipping) return;
    const t = window.setTimeout(() => setVisible(false), SKIP_FADE_MS);
    return () => window.clearTimeout(t);
  }, [skipping]);

  if (!visible) return null;
  return (
    <div className={`intro${skipping ? " skipping" : ""}`} aria-hidden="true" onClick={() => setSkipping(true)}>
      <div className="intro-center">
        <div className="intro-stage">
          <span className="intro-ripple r1" />
          <span className="intro-ripple r2" />
          <span className="intro-ripple r3" />
          <img className="intro-logo" src={logo} alt="" width={220} />
          <div className="intro-mark">
            <div className="intro-mark-glide">
              <img className="intro-mark-beat" src={mark} alt="" width={100} />
            </div>
          </div>
        </div>
        <div className="intro-ecg">
          <svg width="220" height="36" viewBox="0 0 220 36">
            <defs>
              <linearGradient id="intro-ecg-fade" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="220" y2="0">
                <stop offset="0" stopColor="#d32f2f" stopOpacity="0" />
                <stop offset="0.15" stopColor="#d32f2f" />
                <stop offset="0.85" stopColor="#d32f2f" />
                <stop offset="1" stopColor="#d32f2f" stopOpacity="0" />
              </linearGradient>
            </defs>
            <path d={ECG} pathLength={1} fill="none" stroke="url(#intro-ecg-fade)" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span className="intro-ecg-tip" style={{ offsetPath: `path("${ECG}")` }} />
        </div>
        <div className="intro-tagline">Every second, every patient, one screen.</div>
      </div>
      <div className="intro-skip">Click to skip</div>
    </div>
  );
}
