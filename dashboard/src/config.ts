/**
 * Where the dashboard finds its services. Everything comes from the build environment (Vite `VITE_*` variables); none of
 * these is a secret: the publishable key is meant to be public, and the database stays closed to it (see docs/HOSTING.md).
 *
 * Local development sets none of them: the API is reached through the Vite proxy on the same origin, and live updates
 * use the API's own WebSocket (/ws). Hosted builds set all three.
 */
const clean = (v: string | undefined) => (v ?? "").trim().replace(/\/+$/, "");

/** The hosted API's address, e.g. https://emt-api.example.com. Empty: same origin (the dev proxy). */
export const API_BASE = clean(import.meta.env.VITE_API_URL);

/** Supabase project address and publishable key. Both set: live updates use Supabase Realtime instead of /ws. */
export const SUPABASE_URL = clean(import.meta.env.VITE_SUPABASE_URL);
export const SUPABASE_PUBLISHABLE_KEY = clean(import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY);
export const USE_REALTIME = Boolean(SUPABASE_URL && SUPABASE_PUBLISHABLE_KEY);
