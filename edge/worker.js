// MoriSafe edge Worker: one permanent address in front of the tablet.
//
// Visitors (the apps, the website, the admin dashboard) always use this Worker's address. The Worker forwards every
// request to the tunnel that is running on the tablet right now. When the tablet has to open a new tunnel, a script on
// the tablet tells the Worker the new address (POST /__morisafe/register), so nothing the visitors use ever changes.
//
// Needs:  a KV namespace bound as LINK  and  a secret called PROXY_KEY (the same string as PROXY_KEY in the server's .env).

const ORIGIN_KEY = 'origin';
const TUNNEL_RE = /^https:\/\/[a-z0-9-]{3,80}\.trycloudflare\.com$/;
const enc = new TextEncoder();

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith('/__morisafe/')) return control(request, env, url);
    return proxy(request, env, url);
  },
};

// ---------------------------------------------------------------- helpers
function json(status, body, extra = {}) {
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json', 'cache-control': 'no-store', ...extra } });
}

async function sameSecret(a, b) {
  if (!a || !b) return false;
  const [x, y] = await Promise.all([crypto.subtle.digest('SHA-256', enc.encode(a)), crypto.subtle.digest('SHA-256', enc.encode(b))]);
  return crypto.subtle.timingSafeEqual(x, y);
}

const RECONNECTING_PAGE = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="15"><title>MoriSafe is reconnecting</title>
<style>body{font-family:system-ui,sans-serif;background:#f4f7fb;color:#12233a;margin:0;display:grid;place-items:center;min-height:100vh;text-align:center;padding:24px}
main{max-width:360px}h1{font-size:22px;margin:0 0 8px}p{margin:6px 0;color:#4a5b73;line-height:1.5}</style></head>
<body><main><h1>MoriSafe is reconnecting</h1><p>The server is restarting its connection. This page tries again by itself every few seconds.</p>
<p>MoriSafe se reconnecte. Cette page r&eacute;essaie automatiquement.</p></main></body></html>`;

function offline(request) {
  const wantsPage = (request.headers.get('accept') || '').includes('text/html');
  if (wantsPage) {
    return new Response(RECONNECTING_PAGE, { status: 503, headers: { 'content-type': 'text/html; charset=utf-8', 'retry-after': '20', 'cache-control': 'no-store' } });
  }
  return json(503, { error: { code: 'server_offline', message: 'MoriSafe is reconnecting. Try again in a minute.' } }, { 'retry-after': '20' });
}

// The secret as saved in Cloudflare, without any stray space or line break that a shell may have added to it.
const sharedKey = (env) => String(env.PROXY_KEY || '').trim();

// ---------------------------------------------------------------- the tablet reports its current tunnel
async function control(request, env, url) {
  // Anything here needs the shared key. Without it the endpoint looks like it does not exist.
  const allowed = await sameSecret(request.headers.get('x-morisafe-proxy-key'), sharedKey(env));
  if (!allowed) return json(404, { error: { code: 'not_found', message: 'Not found.' } });

  if (url.pathname === '/__morisafe/register' && request.method === 'POST') {
    let body;
    try { body = await request.json(); } catch { return json(400, { error: { code: 'bad_request', message: 'Send JSON like {"url": "https://..."}' } }); }
    const next = String((body && body.url) || '').trim().replace(/\/+$/, '');
    if (!TUNNEL_RE.test(next)) return json(422, { error: { code: 'bad_url', message: 'Only https://<name>.trycloudflare.com addresses are accepted.' } });
    await env.LINK.put(ORIGIN_KEY, next);
    return json(200, { ok: true, url: next });
  }
  if (url.pathname === '/__morisafe/status' && request.method === 'GET') {
    return json(200, { origin: await env.LINK.get(ORIGIN_KEY) });
  }
  return json(404, { error: { code: 'not_found', message: 'Not found.' } });
}

// ---------------------------------------------------------------- everything else goes to the tablet
async function proxy(request, env, url) {
  const origin = await env.LINK.get(ORIGIN_KEY);
  if (!origin) return offline(request);

  const headers = new Headers(request.headers);
  const visitor = request.headers.get('cf-connecting-ip') || '';
  for (const name of [...headers.keys()]) {
    if (name === 'host' || name.startsWith('cf-') || name.startsWith('x-forwarded-') || name === 'x-real-ip' || name.startsWith('x-morisafe-')) headers.delete(name);
  }
  headers.set('x-morisafe-proxy-key', sharedKey(env));
  headers.set('x-morisafe-client-ip', visitor);

  const init = { method: request.method, headers, redirect: 'manual' };
  if (request.method !== 'GET' && request.method !== 'HEAD') init.body = request.body;
  // Fingerprinted files can be kept at Cloudflare. Everything else always comes fresh from the tablet.
  if (!(request.method === 'GET' && url.pathname.startsWith('/assets/'))) init.cache = 'no-store';

  let res;
  try {
    res = await fetch(origin + url.pathname + url.search, init);
  } catch {
    return offline(request);
  }
  // 530 = Cloudflare cannot find the tunnel, 502 = the tunnel is up but the server behind it is not.
  if (res.status === 530 || res.status === 502) return offline(request);

  // A redirect from the server names the tunnel's own address; keep visitors on this permanent address instead.
  const location = res.headers.get('location');
  if (location && location.startsWith(origin)) {
    const out = new Response(res.body, res);
    out.headers.set('location', url.origin + location.slice(origin.length));
    return out;
  }
  return res;
}
