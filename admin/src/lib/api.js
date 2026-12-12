// Single place where the dashboard talks to the MoriSafe API. In a browser the session token lives in sessionStorage
// (cleared when the tab closes). In the Android app it is kept on the phone so reviewers sign in once; the server then
// issues a long session (ADMIN_REMEMBER_DAYS) and still re-checks public.admins on every request, so removing an
// administrator cuts them off at once. Every admin request is checked by the server; hiding a button is only UX.
import { Capacitor } from '@capacitor/core';

export const isApp = Capacitor.isNativePlatform();
// Unset in a production build = same server that served the dashboard (the deployed server serves it at /admin).
const BASE = (import.meta.env.VITE_API_URL || (import.meta.env.DEV ? 'http://localhost:8000' : '')).replace(/\/$/, '');
const KEY = 'morisafe_admin_session';
const store = () => (isApp ? localStorage : sessionStorage);

export const session = {
  get() {
    try {
      const s = JSON.parse(store().getItem(KEY));
      return s && s.expires_at * 1000 > Date.now() ? s : null;
    } catch {
      return null;
    }
  },
  set(s) { try { store().setItem(KEY, JSON.stringify(s)); } catch { /* storage unavailable: the sign-in just will not be remembered */ } },
  clear() { try { store().removeItem(KEY); } catch { /* nothing to clear */ } },
};

export class ApiError extends Error {
  constructor(status, code, message, details) {
    super(message);
    Object.assign(this, { status, code, details });
  }
}

let onExpired = () => {};
export const setOnExpired = (fn) => { onExpired = fn; };

// Opens the connection (DNS, TLS, tunnel) while the app is still starting, so the first real request is quicker.
export const warm = () => { try { fetch(`${BASE}/api/health`, { cache: 'no-store' }).catch(() => {}); } catch { /* ignore */ } };

// Time limit for one try, covering the whole answer (not only its start): reading can take a while on a slow link, but a
// connection that stalls must not freeze the dashboard for ever. Changes get longer because they are never repeated.
const READ_LIMIT = 25000, WRITE_LIMIT = 40000;

export async function api(path, { method = 'GET', body, auth = true } = {}) {
  const headers = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const s = session.get();
  if (auth && s) headers.Authorization = `Bearer ${s.token}`;
  let res, text = '';
  // A failed read is retried quietly before "cannot reach the server" is shown (a refused connection twice, a timeout once):
  // a connection that is just waking up usually answers the second time. Changes (POST, PATCH, DELETE) are never repeated automatically.
  for (let attempt = 0; ; attempt++) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), method === 'GET' ? READ_LIMIT : WRITE_LIMIT);
    try {
      res = await fetch(BASE + path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined, signal: ctl.signal });
      text = res.status === 204 ? '' : await res.text();
      break;
    } catch {
      if (method !== 'GET' || attempt >= (ctl.signal.aborted ? 1 : 2)) throw new ApiError(0, 'network_error', `Cannot reach the MoriSafe server at ${BASE}. Check that it is running.`);
      await new Promise((r) => setTimeout(r, 500 * (attempt + 1)));
    } finally {
      clearTimeout(timer);
    }
  }
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch { data = null; } }
  if (!res.ok) {
    const e = data?.error || {};
    if (res.status === 401 && auth) {
      session.clear();
      onExpired(e.message);
    }
    throw new ApiError(res.status, e.code || `http_${res.status}`, e.message || `Request failed (${res.status}).`, e.details);
  }
  return data;
}
