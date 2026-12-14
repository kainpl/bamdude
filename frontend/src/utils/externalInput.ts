import { useQuery } from '@tanstack/react-query';
import { api, type ExternalInputSettings } from '../api/client';
import { externalSlotIndex } from './trayIds';

/**
 * A person's names and links of a printer's external spool inputs (upstream #3874).
 *
 * Keyed by the input's stored index (255, 0..8): 0 / 1 on single and dual-nozzle printers,
 * 2..8 a direct rack's further inputs. A view holding a global tray id asks through
 * `externalSlotIndex` (utils/trayIds), never by its own arithmetic.
 */

/** The query every view reads a printer's external input settings through (one cache entry per printer). */
export function externalInputsQueryKey(printerId: number | null | undefined) {
  return ['externalInputs', printerId] as const;
}

export function useExternalInputs(printerId: number | null | undefined, enabled = true) {
  return useQuery({
    queryKey: externalInputsQueryKey(printerId),
    queryFn: () => api.getExternalInputs(printerId as number),
    enabled: enabled && typeof printerId === 'number',
    staleTime: 60_000,
  });
}

/** The person's name for the external input of global tray `trayId`, or undefined to keep the default label. */
export function externalInputName(settings: ExternalInputSettings | undefined, trayId: number): string | undefined {
  return externalInputNameAt(settings, externalSlotIndex(trayId));
}

/** The same, for a view that already holds the input's stored index (255, 0..8). */
export function externalInputNameAt(settings: ExternalInputSettings | undefined, extIndex: number): string | undefined {
  const name = settings?.[extIndex]?.name?.trim();
  return name || undefined;
}

// Whitespace, control characters (DEL included), invisible formatting characters (zero-width
// space, bidi marks) and backslashes, which a browser reads as "/".
const UNSAFE_LINK_CHARS = /[\s\p{Cc}\p{Cf}\\]/u;
// Characters a browser refuses or rewrites in a host name; "%" is decoded.
const FORBIDDEN_HOST_CHARS = /[ #%/:<>?@[\\\]^|]/;
// A host a browser reads as an IPv4 address ends in a number (decimal or 0x hex).
const ENDS_IN_A_NUMBER = /^(?:\d+|0[xX][0-9a-fA-F]*)$/;
const IPV4_PART = /^(?:0|[1-9]\d{0,2})$/;

/** Whether the host and port of `rest` (the link after "scheme://") are ones a browser opens as written. */
function authorityIsExact(rest: string): boolean {
  const authority = rest.split(/[/?#]/, 1)[0];
  const hostPort = authority.slice(authority.lastIndexOf('@') + 1);
  let port: string | null;
  if (hostPort.startsWith('[')) {
    const close = hostPort.indexOf(']');
    if (close < 0 || hostPort.slice(1, close).includes('%')) return false;
    const after = hostPort.slice(close + 1);
    if (after && !after.startsWith(':')) return false;
    port = after ? after.slice(1) : null;
  } else {
    const colon = hostPort.indexOf(':');
    const host = colon < 0 ? hostPort : hostPort.slice(0, colon);
    port = colon < 0 ? null : hostPort.slice(colon + 1);
    if (!host || FORBIDDEN_HOST_CHARS.test(host)) return false;
    const labels = host.split('.');
    const last = labels[labels.length - 1] || labels.length === 1 ? labels[labels.length - 1] : labels[labels.length - 2];
    if (ENDS_IN_A_NUMBER.test(last)) {
      if (labels.length !== 4 || !labels.every((part) => IPV4_PART.test(part) && Number(part) <= 255)) return false;
    }
  }
  if (port) {
    if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) return false;
  }
  return true;
}

/**
 * `link` when it is an absolute http(s) URL a browser opens as written, else null.
 *
 * The backend stores only such links; this checks again where the link is rendered, so a row
 * written some other way never becomes a javascript: or data: href. The same rules as the
 * backend (schemas/printer.py `_validate_external_input_link`): `http://` or `https://` written
 * out, nothing a browser would rewrite (a space, a backslash, "%" in the host, a short or hex
 * IPv4 address, an IPv6 zone), a port from 1 to 65535. LAN addresses and plain http are fine.
 */
export function safeExternalLink(link: string | null | undefined): string | null {
  const trimmed = link?.trim();
  if (!trimmed || UNSAFE_LINK_CHARS.test(trimmed)) return null;
  const scheme = /^https?:\/\//i.exec(trimmed);
  if (!scheme || !authorityIsExact(trimmed.slice(scheme[0].length))) return null;
  try {
    const url = new URL(trimmed);
    if ((url.protocol === 'http:' || url.protocol === 'https:') && url.hostname) return url.href;
  } catch {
    // not a URL
  }
  return null;
}

/** The link of the external input of global tray `trayId` when it is safe to open, else null. */
export function externalInputLink(settings: ExternalInputSettings | undefined, trayId: number): string | null {
  return safeExternalLink(settings?.[externalSlotIndex(trayId)]?.link);
}
