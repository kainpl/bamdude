// /__lab/api/*: the lab window and Finger.
//
//   GET  state?window=<token>  { chromeFound, labWindow, finger }
//   POST window { path?, width?, height? }   opens (or brings forward) the lab window
//   POST finger { on, window }                 only from the lab window itself
//
// `labWindow` is true only for the token of the window this server opened, so
// an ordinary tab on the lab's port shows Finger switched off with the reason.
// A POST must come from the lab's own pages: any site the person has open
// could otherwise send one to 127.0.0.1.

import { randomUUID } from 'node:crypto';

import { LabWindow } from './chrome.mjs';
import { isLabHost } from './http-rules.mjs';

const NO_CHROME = 'No Chrome, Edge or Chromium found – run the lab with --chrome <path>';

function json(res, status, body) {
  const text = JSON.stringify(body);
  res.writeHead(status, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(text) });
  res.end(text);
}

async function readJson(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}');
  } catch {
    return {};
  }
}

// A POST always carries an Origin, and it must be the lab's own (127.0.0.1 or
// localhost at its port). Sec-Fetch-Site alone is not enough: to the browser a
// page whose name is rebound to 127.0.0.1 (DNS rebinding) is same-origin with
// itself, but its Origin keeps its own name.
function fromTheLab(req, labOrigin) {
  let origin;
  try {
    origin = new URL(req.headers.origin);
  } catch {
    return false;
  }
  const lab = new URL(labOrigin);
  return origin.protocol === 'http:' && isLabHost(origin.host, Number(lab.port || 80));
}

/**
 * @param {{ chrome: string | null, profile: string, labOrigin: string, openWindow?: typeof LabWindow.open }} options
 *   `labOrigin` e.g. `http://127.0.0.1:5199`; `openWindow` is replaceable for tests
 */
export function createLabController({ chrome, profile, labOrigin, openWindow = (o) => LabWindow.open(o) }) {
  /** @type {{ window: LabWindow, token: string } | null} */
  let current = null;
  const live = () => (current && current.window.isOpen ? current : null);

  return {
    async handle(req, res, url) {
      const name = url.pathname.slice('/__lab/api/'.length);
      if (req.method === 'GET' && name === 'state') {
        const token = url.searchParams.get('window');
        const active = live();
        json(res, 200, {
          chromeFound: Boolean(chrome),
          labWindow: Boolean(active && token && token === active.token),
          finger: Boolean(active && active.window.finger),
        });
        return;
      }
      if (req.method !== 'POST' || (name !== 'window' && name !== 'finger')) {
        json(res, 404, { reason: 'No such lab API' });
        return;
      }
      if (!fromTheLab(req, labOrigin)) {
        json(res, 403, { reason: 'Only the lab’s own pages may ask this' });
        return;
      }
      const body = await readJson(req);
      if (name === 'window') {
        if (!chrome) {
          json(res, 200, { ok: false, reason: NO_CHROME });
          return;
        }
        const active = live();
        if (active) {
          await active.window.focus().catch(() => {});
          json(res, 200, { ok: true });
          return;
        }
        const token = randomUUID();
        const query = new URLSearchParams({ window: token });
        if (typeof body.path === 'string' && body.path.startsWith('/') && !body.path.startsWith('//')) query.set('path', body.path);
        for (const key of ['width', 'height']) if (Number.isInteger(body[key])) query.set(key, String(body[key]));
        try {
          const window = await openWindow({ exe: chrome, profile, url: `${labOrigin}/__lab/?${query}`, token });
          current = { window, token };
          window.onClose(() => {
            if (current?.window === window) current = null;
          });
          json(res, 200, { ok: true });
        } catch (error) {
          json(res, 200, { ok: false, reason: `Could not open the lab window: ${error.message}` });
        }
        return;
      }
      const active = live();
      if (!active || body.window !== active.token) {
        json(res, 409, { reason: 'Finger works only in the lab window, and it is not this one or it was closed' });
        return;
      }
      try {
        await active.window.setFinger(Boolean(body.on));
        json(res, 200, { finger: active.window.finger });
      } catch (error) {
        json(res, 409, { reason: error.message });
      }
    },

    close() {
      current?.window.close();
      current = null;
    },
  };
}
