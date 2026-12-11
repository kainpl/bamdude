// A window the framed app opens on one of its own pages (the Monitor, a camera)
// opens as a lab tab beside the one it came from, at the size the app asked for,
// so it can be tried at other sizes too. Anything else opens as the app asked:
// an empty window it writes into, another site, a download, the lab itself.

const IN_PLACE = new Set(['_self', '_parent', '_top']);
const NOT_A_PAGE = /^\/(?:__lab|api)(?:\/|$)|^\/sw\.js$/;

/** window.open's features as name → value; a bare name is "yes". */
function parseFeatures(features) {
  const map = new Map();
  for (const part of String(features ?? '').split(',')) {
    const [name, value = 'yes'] = part.split('=').map((s) => s.trim().toLowerCase());
    if (name) map.set(name, value);
  }
  return map;
}

const isOn = (value) => value !== undefined && !['no', '0', 'false'].includes(value);

/**
 * The lab tab for `window.open(url, target, features)` called in the frame at
 * `base`: `{ url, features }` to open instead, or null to open as asked.
 */
export function labTab(url, target, features, base) {
  if (url === undefined || url === null || String(url) === '') return null;
  if (target && IN_PLACE.has(String(target).toLowerCase())) return null;
  let page;
  try {
    page = new URL(String(url), base);
  } catch {
    return null;
  }
  if (page.origin !== new URL(base).origin || NOT_A_PAGE.test(page.pathname)) return null;

  const asked = parseFeatures(features);
  const query = new URLSearchParams({ path: page.pathname + page.search + page.hash });
  for (const side of ['width', 'height']) {
    const n = Number(asked.get(side));
    if (Number.isInteger(n) && n > 0) query.set(side, String(n));
  }
  // Popup features would make a small window; only what keeps the tab apart stays.
  const kept = ['noopener', 'noreferrer'].filter((name) => isOn(asked.get(name)));
  return { url: `/__lab/?${query}`, features: kept.join(',') };
}
