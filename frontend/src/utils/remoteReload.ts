/** When a page opened from afar loads itself anew. At home nothing asks for it: both come from the farm's remote side. */

const SEEN_ENTRY = 'bamdude_remote_page';
const CLOSED_AT = 'bamdude_remote_closed_at';
/** A farm that stays closed would otherwise be reloaded without end. */
const CLOSED_AGAIN_MS = 60_000;

/** The one place that reloads, so that a test can watch it. */
export const page = { reload: () => window.location.reload() };

/** Once for each `value` in this tab. Where nothing can be kept nothing would stop the next reload: never there. */
function reloadOnce(key: string, value: string, seen: (kept: string) => boolean): void {
  try {
    const kept = sessionStorage.getItem(key);
    if (kept !== null && seen(kept)) return;
    sessionStorage.setItem(key, value);
  } catch {
    return;
  }
  page.reload();
}

/**
 * BamDude Cloud serves the page and learns a minute late that the farm was updated. `entry` are the files the
 * farm's own page is made of: a page without them is another version's, and is loaded once more – once, whatever
 * comes back.
 */
export function reloadIfAnotherPage(entry: readonly string[]): void {
  const here = new Set(
    [...document.querySelectorAll('script[src], link[href]')].map(
      (tag) => new URL(tag.getAttribute('src') ?? tag.getAttribute('href') ?? '', document.baseURI).pathname,
    ),
  );
  if (entry.every((file) => here.has(file))) return;
  const wanted = entry.join(' ');
  reloadOnce(SEEN_ENTRY, wanted, (kept) => kept === wanted);
}

/** The farm is closed from afar: BamDude Cloud says why, in place of this page. */
export function reloadClosedFarm(): void {
  const now = Date.now();
  reloadOnce(CLOSED_AT, String(now), (kept) => now - Number(kept) < CLOSED_AGAIN_MS);
}
