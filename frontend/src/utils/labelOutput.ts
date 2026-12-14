/**
 * Where a finished label goes: a PDF into a tab the click claimed, a picture to the downloads.
 * Shared by the spool and the order label dialogs.
 */

/**
 * Show the finished PDF in a tab. What happens to it is the person's call —
 * print it, save it, or look and close it.
 *
 * ⚠️ **The tab is opened by the CLICK, not by the response.** Rendering a sheet
 * takes a round trip, and by the time it lands the user gesture has expired: a
 * ``window.open`` there is a popup, blocked by default, and the code fell
 * through to a download nobody asked for. So the blank tab is claimed
 * synchronously and pointed at the blob when it arrives.
 *
 * ⚠️ Do NOT pass `noopener,noreferrer`: per the WindowFeatures spec, `noopener`
 * forces window.open to return `null` even on success, which made the popup
 * fallback fire on EVERY click — the blob tab opened AND a second copy
 * downloaded as bamdude-labels.pdf. Two identical PDFs per click, issue #1628.
 * The blob is same-origin, the destination is a passive PDF tab with no script
 * context, and `noreferrer` is a no-op for blob URLs.
 */
export function claimTab(): Window | null {
  return window.open('', '_blank');
}

export function showPdfInTab(tab: Window | null, blob: Blob): void {
  // A blob with no type is downloaded rather than displayed, whatever the
  // response said — Content-Disposition describes the response, not a blob URL
  // built from its bytes.
  const pdf = blob.type === 'application/pdf' ? blob : new Blob([blob], { type: 'application/pdf' });
  const url = window.URL.createObjectURL(pdf);

  if (tab) {
    tab.location.href = url;
  } else {
    // Popups blocked even for the click itself. A download is worse than a tab
    // but much better than nothing happening at all.
    const a = document.createElement('a');
    a.href = url;
    a.download = 'bamdude-labels.pdf';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }
  setTimeout(() => window.URL.revokeObjectURL(url), 60_000);
}

/** Hand a finished file to the browser's downloads. Nothing to look at first —
 *  a picture is for another program — so no tab is involved. */
export function saveFile(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => window.URL.revokeObjectURL(url), 60_000);
}
