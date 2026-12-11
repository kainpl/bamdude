// What the lab changes in the app's responses, and nothing more.
//
// The product refuses to be framed (`frame-ancestors 'none'`, see
// security_headers_middleware in backend/app/main.py). The lab frames it from
// its OWN origin, so only the proxy's copy of the response is relaxed to
// `'self'` — the backend and Vite keep their headers.

export const PROBE_TAG = '<script type="module" src="/__lab/probe.mjs"></script>';

const LAB_NAMES = ['127.0.0.1', 'localhost'];

/**
 * Whether a request's Host names the lab itself: 127.0.0.1 or localhost at its
 * port. ⚠️ Anything else is refused, before the lab or the app sees it: a site
 * whose name is rebound to 127.0.0.1 (DNS rebinding) keeps that name in Host,
 * and the proxy, which sends the target its own host name, would otherwise
 * carry it past Vite's own Host check to BamDude.
 * @param {string | undefined} host the request's Host header
 * @param {number} port the port the request came in on
 */
export function isLabHost(host, port) {
  const name = String(host ?? '').toLowerCase();
  // A browser leaves port 80 out of Host.
  return LAB_NAMES.some((lab) => name === `${lab}:${port}` || (port === 80 && name === lab));
}

/**
 * Response headers of the app with framing by the lab's own origin allowed.
 * @param {Record<string, string | string[] | undefined>} headers Node's lower-cased response headers
 * @returns {Record<string, string | string[] | undefined>} a copy
 */
export function rewriteAppHeaders(headers) {
  const out = { ...headers };
  const relax = (value) => value.replace(/frame-ancestors[^;]*/i, "frame-ancestors 'self'");
  const csp = out['content-security-policy'];
  if (typeof csp === 'string') out['content-security-policy'] = relax(csp);
  else if (Array.isArray(csp)) out['content-security-policy'] = csp.map(relax);
  delete out['x-frame-options'];
  return out;
}

/**
 * The app's HTML with the lab's probe as the first thing in its head, so the
 * probe runs before any of the app's modules (module scripts run in document
 * order).
 */
export function injectProbe(html) {
  if (html.includes(PROBE_TAG)) return html;
  const head = /<head(\s[^>]*)?>/i.exec(html);
  if (!head) return PROBE_TAG + html;
  const at = head.index + head[0].length;
  return html.slice(0, at) + PROBE_TAG + html.slice(at);
}

/**
 * Where an address the person opened themselves should go: the lab, holding
 * that path in its frame. A window the app opens (the camera popup) is a
 * same-origin navigation and stays the plain app; so do frames, the lab's own
 * paths and anything but a GET.
 * @param {{ method?: string, url?: string, headers: Record<string, string | string[] | undefined> }} request
 * @returns {string | null}
 */
export function labRedirect({ method, url, headers }) {
  if (method !== 'GET' || !url || url.startsWith('/__lab')) return null;
  if (headers['sec-fetch-dest'] !== 'document' || headers['sec-fetch-mode'] !== 'navigate') return null;
  if (headers['sec-fetch-site'] !== 'none') return null;
  return `/__lab/?path=${encodeURIComponent(url)}`;
}

/**
 * Served as /sw.js on the lab's port. BamDude's own worker would cache pages
 * for an origin nobody updates; this one removes itself and its caches.
 */
export const SW_KILL_SWITCH = `// Viewport Lab: no service worker on the lab's origin.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.map((key) => caches.delete(key)));
    await self.registration.unregister();
  })());
});
`;
