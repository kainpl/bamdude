/**
 * The wire, typed once for the whole app.
 *
 * ⚠️ **A string union here is a claim about the SERVER, not a preference.** Keep
 * a field narrow only where the server documents a closed set and validates it
 * (`ProductAttachment.source` / `category` — a Pydantic `Literal` refuses
 * anything else); where the server emits an open set the union follows the
 * server and stays wide (`DiagnosticCheck.id`, whose members a backend release
 * adds to freely — two of them went unnamed here for months while the modal
 * rendered them regardless). A union narrower than the wire does not prevent
 * the value arriving; it only makes TypeScript describe a payload nobody sends.
 */
import type {
  ArchivePlatesResponse,
  LibraryFilePlatesResponse,
  MixedFilament,
  ObjectSlotSettings,
  PlateMetadata,
  ProjectMixFields,
  ProjectSlotSettings,
  PlateObjectsResponse,
} from '../types/plates';
import type { MonitorSnapshot, MonitorView } from '../features/monitor/types';
import type { PrintOptions as PrintDialogOptions } from '../components/PrintModal/types';
import { isMonitorKioskLocation } from '../features/monitor/location';
import { createPrinterStatusBatcher } from './printerStatusBatch';
import { getInterfaceLanguage } from '../i18n/languages';
import { createIdBatcher } from '../utils/idBatch';
import { bumpPresetContext } from '../utils/presetContext';
import { farmRead, farmReadBudget } from './farmReadBudget';

export type PrintStateAction =
  | 'align_terminal_item' | 'fill_estimated_end_and_align' | 'release_orphan_header' | 'delete_stale_item'
  | 'close_interrupted_attempt' | 'close_interrupted_print' | 'clear_terminal_runtime_context' | 'cancel_terminal_claims' | 'settle_swap_by_operator'
  | 'restore_gate_owner_row';
/** A run the printer's process still holds in memory (kind ``runtime``): what the operator reads beside it. */
export interface PrintStateRuntimeView {
  context: { archive_id: number; queue_item_id: number | null; origin: string } | null;
  queue_paused: boolean | null; plate_gate: boolean | null; preheat_pinned: string[] | null;
  temperatures: Record<'bed' | 'bed_target' | 'chamber' | 'chamber_target', number | null> | null;
  age_seconds: number;
}
/** A queued job whose start keeps being deferred behind the same blocker (kind ``episode``). */
export interface PrintStateEpisodeView {
  attempts: number; span_seconds: number;
  /** The row that explains it -- the context holding the printer -- when that row is on the page. */
  related: { kind: 'runtime' | 'header'; target_id: number } | null;
  /** ``false`` once no new attempt came for a while: inactive, not resolved. */
  active: boolean; quiet_seconds: number;
}
/** The printer's latest in-memory repair, read from the audit: why its queue may be paused. */
export interface PrintStateLastRepair {
  at: string | null; archive_id: number | null; queue_was_paused: boolean;
  outcome: 'applied' | 'not_applied_changed' | null; reason: string | null; process_ended: boolean;
}
/** Since when the stalled-start records reach back, and how many were dropped. */
export interface PrintStateStallTracking { since_seconds: number; evicted: number }
/** A queue row nothing will ever clean up (backend ``services/queue_leftovers.py``). */
export interface QueueLeftover {
  kind: 'finished_row' | 'orphan_assignment';
  item_id: number | null; auto_item_id: number | null;
  printer_id: number | null; printer_name: string | null;
  archive_id: number | null; name: string | null; completed_at: string | null;
  /** The archive's swap hold, when that is what kept the row. */
  hold_reason: string | null;
  retirable: boolean;
  /** Why a superseded row is still kept; null when it may be retired. */
  keep_reason: string | null;
}
export interface QueueLeftoversRetireResult {
  retired_item_ids: number[]; retired_orphan_ids: number[];
  skipped: { kind: QueueLeftover['kind']; item_id: number | null; auto_item_id: number | null; reason: string }[];
}
export interface PrintStateIssue extends Partial<PrintStateRuntimeView>, Partial<PrintStateEpisodeView> {
  can_confirm_completed?: boolean;
  /** Shown for information and never counted as a problem: a phase still under way, a stall gone quiet. */
  observation?: boolean;
  last_repair?: PrintStateLastRepair | null;
  /** ``null`` only for a runtime row of a printer that has no queue: shown, never repairable. */
  printer_id: number; printer_name: string; queue_id: number | null;
  kind: 'item' | 'header' | 'archive' | 'runtime' | 'episode' | 'repair';
  target_id: number;
  members?: {id: number; status: string}[]; member_count?: number | null;
  item_id: number | null; archive_id: number | null; code: string; actions: PrintStateAction[];
  blocked_reasons: string[]; live_mode: 'inactive' | 'successor' | 'unknown';
  observed_at: number | null; started_at: string | null; completed_at: string | null;
}
export interface PrintStateIssuePage {
  issues: PrintStateIssue[]; next_cursor: string | null; truncated: boolean; checked_at: string;
  stall_tracking?: PrintStateStallTracking;
}
export interface PrintStatePreviewInput {
  kind: 'item' | 'header' | 'runtime' | 'archive'; target_id: number; action: PrintStateAction; confirmed_completed: boolean;
  confirmed_idle?: boolean; confirmed_manual_swap?: boolean;
  operator_outcome?: 'interrupted' | 'unknown' | 'completed';
  note: string;
}
/** What an in-memory repair removes: the held run, and whether its start and dispatch's registrations go too. */
export interface PrintStateRuntimeRelease {
  archive_id: number; admission: boolean; macro_selection: boolean; swap_config: boolean;
}
export interface PrintStatePreview {
  estimate?: { started_at: string; duration_seconds: number; completed_at: string } | null;
  members?: {id: number; status: string; archive_id: number | null}[];
  swap_mode_enabled?: boolean | null;
  preview_token: string; action: PrintStateAction; archive_preserved: boolean; expires_in: number;
  before: Record<'queue' | 'item' | 'archive', Record<string, unknown>>;
  after: Record<'queue' | 'item' | 'archive', Record<string, unknown>> & {
    delete_item: boolean; runtime?: PrintStateRuntimeRelease;
    members?: { id: number; status: string; completed_at: string; error_code: string }[];
    settlement?: { stage: string; archive_id: number; pending_only?: boolean };
  };
  /** Present for the in-memory repair only. */
  runtime?: Omit<PrintStateRuntimeView, 'age_seconds'>;
}
/** How an in-memory repair ended: applied, refused after its pause, or unknown to history. */
export type PrintStateRuntimeOutcome = 'applied' | 'not_applied_changed' | 'outcome_unconfirmed';
/** The outcome row of an in-memory repair, as history attaches it to its intent. */
export interface PrintStateOutcomeRecord {
  id: string; operation_id: string; outcome: Exclude<PrintStateRuntimeOutcome, 'outcome_unconfirmed'>;
  reason: string | null;
}
export interface PrintStateAudit {
  members?: {id: number; archive_id: number | null; before_status: string; after_status: string}[];
  id: string; action: PrintStateAction; printer_id: number; queue_id: number;
  item_id: number | null; archive_id: number | null; note?: string; actor_label?: string; created_at?: string;
  /** Apply of the in-memory repair: its answer. */
  operation_id?: string; reason?: string | null; queue_paused?: boolean; queue_was_paused?: boolean;
  outcome?: PrintStateRuntimeOutcome | PrintStateOutcomeRecord | null;
  operator_outcome?: 'interrupted' | 'unknown' | 'completed';
  /** Response-only observation after closing a stopped print; absent in history and on replay. */
  context_released?: boolean;
  /** History of the in-memory repair: an intent whose process ended before an outcome was recorded. */
  process_ended?: boolean;
}

// Re-pricing recorded usage — mirrors backend/app/schemas/statistics.py.
export interface UsageRepriceRequest {
  spool_id: number | null;
  date_from: string | null;
  date_to: string | null;
  dry_run: boolean;
}
export interface UsageRepriceResult {
  dry_run: boolean;
  rows: number;
  rows_changed: number;
  archives_changed: number;
  orders_changed: number;
  cost_before: number;
  cost_after: number;
}

/**
 * The sentences of an `X-Label-Warnings` response header.
 *
 * A header holds Latin-1 only, so the server percent-encodes the sentences as
 * UTF-8 and joins them with ` | `. Both forms are read — the encoded one, and a
 * value sent as it is — and a value that does not decode (a bare `%` in a plain
 * sentence) is taken as it came: a warning is never worth failing a preview for.
 */
export function parseLabelWarnings(raw: string | null | undefined): string[] {
  if (!raw) return [];
  let text = raw;
  try {
    text = decodeURIComponent(raw);
  } catch {
    /* not percent-encoded: the value as it came */
  }
  return text.split(' | ').filter(Boolean);
}

export interface BackupRestoreResult {
  success: boolean;
  message: string;
  code?: string;
  receipt?: string;
  duplicateGroups?: number;
}

export class ApiError extends Error {
  calibrationReceipt?: string;
  duplicateGroups?: number;
  printerId?: number;
  archiveId?: number;
  /** The open downtime record a manual one met (`record_already_open`). */
  recordId?: number;
  /** The catalogue item an edit would have merged into (`item_identity_taken`). */
  itemId?: number;
  /** How much of a part is in stock, when a write-off asked for more (`not_enough_stock`). */
  available?: { quantity: number; unit: string };
  status: number;
  retryAfterMs?: number;
  /**
   * The machine-readable refusal code, when the server sent one.
   *
   * ⚠️ **The message is prose and must never be branched on** (CLAUDE.md). A
   * refusal the frontend has to REACT to carries a code in its detail —
   * `{code, params, message}` for the filament-routing / queue-source family,
   * `{error, message}` elsewhere — and this is where that code arrives, so a
   * caller can tell `source_copy_busy` (ask again) from `source_unreadable`
   * (the file is gone) without matching English sentences that are translated
   * server-side anyway.
   */
  code?: string;
  /**
   * The elements a refusal is about, when it names them (WS-13 E10 R03): the variants
   * batch answers `{error, message, group, option}`, each an id or the draft's temp id.
   * A dialog points at the field — or brings back a row it no longer has — by these,
   * never by the translated sentence. `customer` — the namesake a `name_taken` warning
   * means (WS-13 E11 A01).
   */
  refs?: { group?: number | string; option?: number | string; customer?: number };
  /**
   * The jobs a refusal is about, each with its own reason code (swap declaration refresh: `job_not_refreshable`,
   * `jobs_changed`). A dialog marks those rows; the sentence stays prose.
   */
  jobs?: { kind: string; id: number; reason?: string }[];
  /**
   * Why a combination of variant options cannot be ordered, when the refusal says
   * (`combination_unavailable`: `{error, message, reasons}`) — name snapshots the dialog
   * composes into sentences (`partBinding.reasonText`); only well-formed entries.
   */
  reasons?: CombinationReason[];
  /**
   * Why a refusal with one code was given, when it says (C047 S43): `spoolman_print_in_progress`
   * answers `{error, reason, message}` — `charge_window` (a print is being charged, a moment) or
   * `print_accounting` (a print accounts in Spoolman, after it ends). A caller picks its text by it.
   */
  reason?: string;
  /** The spool a refusal names (C047 S37 `spool_created_not_bound`: created in Spoolman, not bound;
   *  `tag_already_linked`: the spool that carries the tag). */
  spoolId?: number;
  /** `stock_changed` (write-off / manual issue): each row whose shelf no longer shows what the
   *  dialog read — `expected` what it read, `current` what is there now. */
  stockRows?: StockChangedRow[];
  /** The reason codes of a Spoolman delete refused as in use (C047 §C2): `usage_history`, `print_tag`, `open_print`. */
  spoolInUseReasons?: string[];
  /** `sku_ambiguous` (spec workshop-variant-skus, rule 8): the SKU this one would be as specific as. */
  skuWith?: { id: number; sku: string };
  /** `sku_set_taken`: the SKU that already holds this set of options. */
  skuHolder?: string;
  /** A mixed filament's refusal (`mixed_filament_*`, G01·Н §10): the mix's slot IN THE FILE and the field
   *  an edit was refused for. The dialog says it again with the number it shows. */
  mixSlot?: number;
  mixField?: string;
  /** `cloud_edit_refused`: the id the deleted Bambu Cloud preset was posted again under, or null
   *  when it was not (or whether the edit was saved could not be found out). */
  restoredSettingId?: string | null;
  /** `cloud_edit_refused` with no restored id: the token a create hands back (`replaces_token`) to
   *  prove the loss, so what named the lost preset follows the new one; null when there is none. */
  lostToken?: string | null;
  /** `cloud_edit_refused`: what still names the preset's old id (`database`, `spoolman`, or for a
   *  preset gone with no new id `database_lost`, `spoolman_lost`). */
  referencesLeftBehind?: string[];
  constructor(message: string, status: number, code?: string, retryAfterMs?: number) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.retryAfterMs = retryAfterMs;
  }
}

import type { AppliedEntry } from '../utils/reportingStatus';
import { byLocationName } from '../utils/locationOrder';
import { statusApiPath, type CameraSource } from '../utils/cameraSource';

const API_BASE = '/api/v1';

// Auth token storage
let authToken: string | null = localStorage.getItem('auth_token');
let authEpoch = 0;

// Proactive-refresh plumbing — see ``scheduleProactiveRefresh`` below.
const REFRESH_SAFETY_MS = 60_000;
// setTimeout delays larger than int32 ms wrap negative ⇒ instant-fire.
// 2_147_483_000 ms ≈ 24.85 days.
const MAX_TIMEOUT_MS = 2_147_483_000;
let proactiveRefreshTimer: number | null = null;

/**
 * Decode a JWT payload (the middle base64url-encoded segment). We don't
 * verify the signature — that's the server's job — we only need ``exp``
 * to schedule a proactive refresh before the token dies.
 */
function decodeJwt(token: string): { exp?: number; iat?: number; sub?: string } | null {
  try {
    const payload = token.split('.')[1];
    if (!payload) return null;
    const json = atob(payload.replace(/-/g, '+').replace(/_/g, '/'));
    return JSON.parse(json);
  } catch {
    return null;
  }
}

// Defaults to our own token; takes an explicit one so a sibling tab's stored
// token can be checked for freshness before we adopt it.
function tokenExpiryMs(token: string | null = authToken): number | null {
  if (!token) return null;
  const decoded = decodeJwt(token);
  if (!decoded?.exp) return null;
  return decoded.exp * 1000;
}

/**
 * True when the access token is within ``REFRESH_SAFETY_MS`` of expiry (or
 * already past it). ``request()`` checks this before sending so the network
 * call goes out with a fresh token instead of triggering the reactive 401
 * dance — which the browser's network panel logs even when JS recovers
 * cleanly. Returns ``false`` when we can't read the expiry (non-JWT token
 * or decode failure) — in that case the reactive path still catches it.
 */
function isTokenNearExpiry(): boolean {
  const exp = tokenExpiryMs();
  if (exp === null) return false;
  return Date.now() >= exp - REFRESH_SAFETY_MS;
}

/**
 * Arm a one-shot timer that fires ``refreshAccessToken()`` shortly before
 * the current token's ``exp``. Re-armed on every successful ``setAuthToken``
 * (login / refresh response / page reload with a still-valid stored token).
 *
 * Without this every long-idle tab would hit the reactive 401 path on
 * refocus — the request still completes (refresh + retry), but the browser
 * console fills with one red 401 entry per parallel query (10–40 of them on
 * Archives / Print queue). Proactive refresh keeps the token green so no
 * request leaves with a dead token in the first place.
 */
function scheduleProactiveRefresh() {
  if (proactiveRefreshTimer !== null) {
    window.clearTimeout(proactiveRefreshTimer);
    proactiveRefreshTimer = null;
  }
  // A TV opened in an already signed-in browser must never refresh or use
  // that wider session just because a shared module was imported.
  if (isMonitorKioskLocation()) return;
  const exp = tokenExpiryMs();
  if (exp === null) return;
  // Jitter, because the deadline is derived from the token itself: every tab
  // holding it computes the identical instant and they all fire together.
  // Web Locks already serialises them, so this is only about not queueing the
  // whole browser on one lock at the same millisecond — belt to that braces.
  const jitter = Math.random() * 5000;
  const delay = Math.max(0, exp - Date.now() - REFRESH_SAFETY_MS - jitter);
  proactiveRefreshTimer = window.setTimeout(() => {
    proactiveRefreshTimer = null;
    // Fire-and-forget: a successful refresh re-arms via setAuthToken; a
    // failed one falls through to the next request's reactive 401 handler
    // which dispatches ``bamdude:auth-invalidated``.
    void refreshAccessToken().catch(() => { /* Transient auth outage: retain the token for the next request. */ });
  }, Math.min(delay, MAX_TIMEOUT_MS));
}

export function setAuthToken(token: string | null) {
  if ((authToken === null) !== (token === null)
    || (authToken && token && decodeJwt(authToken)?.sub !== decodeJwt(token)?.sub)) {
    authEpoch++;
    farmReadBudget.reset();
  }
  authToken = token;
  if (token) {
    localStorage.setItem('auth_token', token);
    scheduleProactiveRefresh();
  } else {
    localStorage.removeItem('auth_token');
    if (proactiveRefreshTimer !== null) {
      window.clearTimeout(proactiveRefreshTimer);
      proactiveRefreshTimer = null;
    }
  }
}

// Initial arm on module load — picks up a still-valid token left in
// localStorage from a previous session.
if (authToken) {
  scheduleProactiveRefresh();
}

export function getAuthToken(): string | null {
  return authToken;
}

// Stream token for image/video URLs loaded via <img>/<video> tags
// (these can't send Authorization headers, so a query param token is used)
let streamToken: string | null = null;
const streamTokenListeners = new Set<() => void>();

export function setStreamToken(token: string | null) {
  if (token === streamToken) return;
  streamToken = token;
  streamTokenListeners.forEach((listener) => listener());
}

/** Told when the stream token changes — for `useSyncExternalStore`. The owner
 *  of a live stream image re-renders on it and gives the image its new address
 *  itself, once (`useCameraImageRef`). */
export function subscribeStreamToken(listener: () => void): () => void {
  streamTokenListeners.add(listener);
  return () => {
    streamTokenListeners.delete(listener);
  };
}

export function getStreamToken(): string | null {
  return streamToken;
}

/** Append the stream token to a URL if available (for <img>/<video> src). */
export function withStreamToken(url: string): string {
  if (!streamToken) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}token=${encodeURIComponent(streamToken)}`;
}

// Media token for every OTHER picture and video an <img>/<video> loads — thumbnails,
// plates, covers, timelapses (audit D9 a2). Minted by any signed-in user and bound
// to them, so the server checks the resource's own permission and ownership. The
// two tokens are NOT interchangeable: the camera refuses this one, and every other
// picture refuses the camera's — so a URL picks by what it serves.
let mediaToken: string | null = null;
const mediaTokenListeners = new Set<() => void>();

export function setMediaToken(token: string | null) {
  if (token === mediaToken) return;
  mediaToken = token;
  mediaTokenListeners.forEach((listener) => listener());
}

/** Told when the media token changes — for `useSyncExternalStore`. A queued picture rendered
 *  before the token waits for it here (`QueuedImg`). */
export function subscribeMediaToken(listener: () => void): () => void {
  mediaTokenListeners.add(listener);
  return () => {
    mediaTokenListeners.delete(listener);
  };
}

export function getMediaToken(): string | null {
  return mediaToken;
}

// The routes that take the CAMERA token; every other `/api/v1/` picture takes the
// media token. The job's cover (`/camera-cover`) is a picture, not the camera.
const CAMERA_MEDIA_PATH =
  /\/api\/v1\/(?:printers\/\d+\/camera\/(?:stream|snapshot|plate-detection\/)|cameras\/\d+\/(?:stream|snapshot)(?:[?#]|$))/;

/** Whether an `<img>`/`<video>` source is a camera route (stream token) rather than media. */
export function isCameraMediaPath(url: string): boolean {
  return CAMERA_MEDIA_PATH.test(url);
}

/**
 * Append the media token to a same-origin API picture URL (for <img>/<video> src).
 *
 * Anything else — a `data:` or `blob:` URL, an external address — is returned
 * untouched, which lets a caller wrap a URL the server handed over without
 * knowing what it is. Bare until the token has arrived; the retrofit in
 * `useStreamTokenSync` stamps what rendered before it.
 */
export function withMediaToken(url: string): string {
  if (!mediaToken || !url.startsWith(`${API_BASE}/`)) return url;
  const sep = url.includes('?') ? '&' : '?';
  return `${url}${sep}token=${encodeURIComponent(mediaToken)}`;
}

/** Whether *url* is an API picture that takes the media token and carries no token yet — one that
 *  rendered before the token arrived. */
export function lacksMediaToken(url: string): boolean {
  return url.startsWith(`${API_BASE}/`) && !isCameraMediaPath(url) && !/[?&]token=/.test(url);
}

/** `?v=…&size=…` for a part picture: the version first, so the token lands after both. */
function partImageQuery(v: string | null, size: PartImageSize): string {
  return v ? `?v=${encodeURIComponent(v)}&size=${size}` : `?size=${size}`;
}

/**
 * A multipart upload, which `request()` cannot carry.
 *
 * `request()` sets `Content-Type: application/json` on every call; with a
 * `FormData` body that header would replace the one the browser writes, and the
 * multipart boundary would be lost — the server then sees a body it cannot
 * parse and answers 422 on a perfectly good file. So the headers are built by
 * hand here and the content type is deliberately left to `fetch`.
 *
 * ⚠️ **Everything else about the call is `request()`'s, deliberately.** The
 * proactive pre-expiry refresh, the reactive 401 → refresh → retry, the
 * session-invalidated broadcast and the `ApiError` (not a bare `Error`, which
 * no caller can branch on) all come from the same two helpers `request()` uses.
 * They were missing here for one release, and the cost was specific: an upload
 * started on a tab that had been idle past the access token's hour died with a
 * bare "Not authenticated" toast and lost the file the operator had picked,
 * while every JSON call beside it recovered silently.
 *
 * A `FormData` body survives the retry: `fetch` serialises it per call, it is
 * not a consumed stream.
 */
async function sendForm<T>(
  endpoint: string,
  formData: FormData,
  method: 'POST' | 'PUT' = 'POST',
  __isRetry = false,
): Promise<T> {
  if (authToken && !__isRetry && isTokenNearExpiry()) {
    await refreshAccessToken();
  }
  // ⚠️ The same timezone header `request()` sends. A multipart call is a call
  // like any other — a product import answers with dated notes, an upload's
  // response carries `uploaded_at` — and "every request carries it" is the only
  // version of this rule that cannot be forgotten on the next new endpoint.
  // No `Content-Type`: the browser sets it, boundary and all.
  const interfaceLanguage = getInterfaceLanguage();
  const headers: Record<string, string> = {
    ...(clientTimeZone ? { 'X-Client-Timezone': clientTimeZone } : {}),
    ...(interfaceLanguage ? { 'X-BamDude-Language': interfaceLanguage } : {}),
  };
  if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
  const response = await fetch(`${API_BASE}${endpoint}`, {
    method,
    headers,
    body: formData,
    cache: 'no-store',
    credentials: 'include',
  });
  if (!response.ok) {
    // Either throws, or says "refreshed — send it again".
    await handleErrorResponse(response, __isRetry);
    return sendForm<T>(endpoint, formData, method, true);
  }
  const contentLength = response.headers.get('content-length');
  if (response.status === 204 || contentLength === '0') {
    return undefined as T;
  }
  return response.json();
}

/** How an upload that takes minutes is followed, and given up. */
export interface FollowedUpload {
  onProgress: (percent: number) => void;
  signal: AbortSignal;
}

/**
 * POST a file as the body itself and say how much of it has gone. The one call that is no `fetch`: that one
 * does not tell. Its headers, its one retry after a 401 and its errors are `request()`'s – a connection that
 * broke is a `TypeError`, a stopped one an `AbortError`.
 */
async function sendFile<T>(endpoint: string, file: File, on: FollowedUpload, __isRetry = false): Promise<T> {
  on.signal.throwIfAborted();
  if (authToken && !__isRetry && isTokenNearExpiry()) {
    await refreshAccessToken();
    on.signal.throwIfAborted();
  }
  const interfaceLanguage = getInterfaceLanguage();
  const headers: Record<string, string> = {
    'Content-Type': 'application/octet-stream',
    ...(clientTimeZone ? { 'X-Client-Timezone': clientTimeZone } : {}),
    ...(interfaceLanguage ? { 'X-BamDude-Language': interfaceLanguage } : {}),
    ...(authToken ? { Authorization: `Bearer ${authToken}` } : {}),
  };
  const response = await new Promise<Response>((resolve, reject) => {
    const sending = new XMLHttpRequest();
    const stop = () => sending.abort();
    const settled = (settle: () => void) => () => {
      on.signal.removeEventListener('abort', stop);
      settle();
    };
    sending.open('POST', `${API_BASE}${endpoint}`);
    sending.withCredentials = true;
    for (const [name, value] of Object.entries(headers)) sending.setRequestHeader(name, value);
    sending.upload.onprogress = ({ lengthComputable, loaded, total }) => {
      if (lengthComputable && total > 0) on.onProgress(Math.floor((loaded / total) * 100));
    };
    sending.onload = settled(() => resolve(new Response(sending.responseText || null, { status: sending.status })));
    sending.onerror = settled(() => reject(new TypeError('Failed to fetch')));
    sending.onabort = settled(() => reject(new DOMException('The upload was stopped.', 'AbortError')));
    on.signal.addEventListener('abort', stop);
    sending.send(file);
  });
  if (!response.ok) {
    // Either throws, or says "refreshed — send it again".
    await handleErrorResponse(response, __isRetry, on.signal);
    return sendFile<T>(endpoint, file, on, true);
  }
  return response.json();
}

/**
 * POST a JSON body and take a file back (a PDF, a PNG, a ZIP), with the headers every call
 * carries: the time zone and the interface language, as `request()` sends them, and the
 * token, refreshed once on a 401. A refusal is an `ApiError` with the server's sentence.
 */
async function postForFile(endpoint: string, body: unknown, signal?: AbortSignal, __isRetry = false): Promise<Response> {
  if (authToken && !__isRetry && isTokenNearExpiry()) {
    await refreshAccessToken();
  }
  const interfaceLanguage = getInterfaceLanguage();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    ...(clientTimeZone ? { 'X-Client-Timezone': clientTimeZone } : {}),
    ...(interfaceLanguage ? { 'X-BamDude-Language': interfaceLanguage } : {}),
  };
  if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
  const response = await fetch(`${API_BASE}${endpoint}`, {
    method: 'POST',
    headers,
    body: JSON.stringify(body),
    signal,
    cache: 'no-store',
    credentials: 'include',
  });
  if (response.status === 401 && !__isRetry && (await refreshAccessToken())) {
    return postForFile(endpoint, body, signal, true);
  }
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiError(formatErrorDetail(error.detail, response.status), response.status);
  }
  return response;
}

/** Extensions the desktop slicers open over the handoff. */
const SLICER_URL_EXTENSIONS = ['3mf', 'stl', 'step', 'stp'];

/**
 * Sanitize + extension-normalise a filename intended to be served as the
 * tail segment of a slicer-token download URL (``…/dl/<token>/<filename>``).
 *
 * Two reasons:
 * 1. The slicer (BambuStudio / OrcaSlicer) picks its loader from the final
 *    extension, not from the bytes. The name has to end in the file's real
 *    type: an STL handed over as ``x.stl.3mf`` is read as a 3MF and opens
 *    empty (upstream #3849). A display name without an extension gets the
 *    file's type, or ``.3mf`` when the type is not known (upstream #1413).
 * 2. URL path separators and fragment characters in the display name
 *    (``/``, ``\``, ``?``, ``#``) confuse both URL parsing and the
 *    slicer's own filename handling, so strip them out before encoding.
 *
 * Mirrors upstream Bambuddy #1416 / commit feb44a9d and #3849 / 38de0d752.
 */
function buildSlicerUrlFilename(filename: string, fileType?: string | null): string {
  const safe = filename.replace(/[/\\?#]/g, '_');
  const lower = safe.toLowerCase();
  const type = (fileType || '').toLowerCase();
  if (type) return lower.endsWith(`.${type}`) ? safe : `${safe}.${type}`;
  return SLICER_URL_EXTENSIONS.some((ext) => lower.endsWith(`.${ext}`)) ? safe : `${safe}.3mf`;
}

/** `&storage=…`, or nothing at all — an omitted storage lets the backend pick
 *  the printer's default medium, which is not the same as asking for external. */
function storageParam(storage?: string): string {
  return storage ? `&storage=${encodeURIComponent(storage)}` : '';
}

function parseContentDispositionFilename(header: string | null): string | null {
  if (!header) return null;
  // RFC 5987: filename*=utf-8''percent-encoded-name
  const rfc5987Match = header.match(/filename\*=(?:UTF-8|utf-8)''(.+?)(?:;|$)/);
  if (rfc5987Match) {
    try { return decodeURIComponent(rfc5987Match[1]); } catch { /* fall through */ }
  }
  // Standard: filename="name" or filename=name
  const standardMatch = header.match(/filename="?([^";\n]+)"?/);
  return standardMatch?.[1] || null;
}

// Sliding-session refresh plumbing. When the server rejects an access token
// with "Token has expired" / "Could not validate credentials", we try
// POST /auth/refresh once (the HttpOnly refresh cookie flows automatically
// because credentials: 'include' is set below). On success we replace the
// stored access token and retry the original request — transparent to the
// caller. Only when refresh ALSO fails do we dispatch the auth-invalidated
// event that redirects to /login.
//
// Concurrent 401s (typical on tab-refocus when 4–5 queries fire in parallel
// and the old access token is dead for all of them) coalesce onto a single
// /auth/refresh call via this module-level promise singleton — without it
// each query would spawn its own refresh, racing against rotation and
// tripping the backend's reuse-detection on the second one in.
const REFRESH_ERROR_MESSAGES = [
  'Could not validate credentials',
  'Token has expired',
];
// Messages that mean the user is really logged out (account deactivated,
// etc.) — these skip the refresh attempt and fall straight through to the
// invalidation event.
const NON_REFRESHABLE_401_MESSAGES = [
  'User not found or inactive',
  'Invalid API key',
  'API key has expired',
];
let refreshAccessTokenPromise: Promise<boolean> | null = null;

// The singleton above coalesces within ONE tab. It cannot coalesce across
// tabs — each tab is a separate JS context holding its own module instance,
// while they all share the single HttpOnly refresh cookie. Two tabs therefore
// send the same cookie to /auth/refresh and the backend, quite correctly, sees
// the second as a replay.
//
// And they do not collide by chance: `scheduleProactiveRefresh` derives its
// delay from the token's own `exp`, so every tab holding that token reaches the
// same absolute deadline within milliseconds. Two tabs open meant a revoked
// session roughly once an hour, which users reported as "the token randomly
// expires".
//
// Web Locks serialises them. Unsupported (older Safari) falls through to the
// old behaviour, which the backend's grace window now tolerates anyway — the
// lock removes the collision, the grace survives the ones it cannot.
const REFRESH_LOCK = 'bamdude:auth-refresh';

/** A sibling tab's token from localStorage, when it is newer than ours. */
function adoptSiblingToken(): boolean {
  try {
    const stored = localStorage.getItem('auth_token');
    if (!stored || stored === authToken) return false;
    // Only adopt something that actually outlives what we hold — a stale value
    // left by a logged-out tab must not resurrect a dead session.
    const storedExp = tokenExpiryMs(stored);
    if (storedExp === null || storedExp <= Date.now()) return false;
    setAuthToken(stored);
    return true;
  } catch {
    return false;
  }
}

async function doRefresh(): Promise<boolean> {
  // Another tab may have rotated while we queued on the lock; taking its token
  // is both cheaper and safer than spending our cookie on a second rotation.
  if (adoptSiblingToken()) return true;
  const response = await fetch(`${API_BASE}/auth/refresh`, {
    method: 'POST',
    cache: 'no-store',
    credentials: 'include',
  });
  if (!response.ok) {
    // A definitive refusal may be a lost race with another tab's rotation.
    if (adoptSiblingToken()) return true;
    if (response.status === 401) return false;
    // Infrastructure failure is not an invalid session. Propagate it instead
    // of letting the original expired-token response erase the saved token.
    throw new ApiError('Authentication is temporarily unavailable', response.status);
  }
  const body = await response.json().catch(() => null);
  if (typeof body?.access_token === 'string' && body.access_token) {
    setAuthToken(body.access_token);
    return true;
  }
  throw new ApiError('Authentication is temporarily unavailable', 503);
}

async function refreshAccessToken(): Promise<boolean> {
  if (refreshAccessTokenPromise) return refreshAccessTokenPromise;
  refreshAccessTokenPromise = (async () => {
    try {
      if (typeof navigator !== 'undefined' && navigator.locks?.request) {
        return await navigator.locks.request(REFRESH_LOCK, doRefresh);
      }
      return await doRefresh();
    } finally {
      // Null-out only after the awaiting callers resolve so every queued
      // consumer sees the same outcome. Next 401 wave starts fresh.
      refreshAccessTokenPromise = null;
    }
  })();
  return refreshAccessTokenPromise;
}

/**
 * A file the API serves behind a permission, as a blob — for a viewer or a download.
 *
 * Not `request<T>()` — the body is a file, not JSON — but on its terms: the token is
 * refreshed first when it is about to expire and once more after a 401, and a refusal is
 * the server's sentence, never «HTTP 401» (WS-13 E4 final review M10). A bare fetch with
 * the stored token failed for good an hour into a session until something else refreshed
 * it. Order attachments and product documents both read through it (E9 R07).
 */
export async function fetchAuthorizedBlob(url: string): Promise<Blob> {
  if (authToken && isTokenNearExpiry()) await refreshAccessToken();
  const send = () => fetch(url, { headers: authToken ? { Authorization: `Bearer ${authToken}` } : {} });
  let response = await send();
  if (response.status === 401 && (await refreshAccessToken())) response = await send();
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiError(formatErrorDetail(error.detail, response.status), response.status);
  }
  return response.blob();
}

/**
 * Turn a FastAPI error body's ``detail`` field into a human-readable string.
 *
 * Accepts the three shapes the backend emits:
 *   1. ``"Some message"`` — plain HTTPException detail. Returned verbatim.
 *   2. ``[{loc, msg, ...}, ...]`` — Pydantic 422 validation errors. Each
 *      entry's ``msg`` is surfaced (with the "Value error, " prefix
 *      stripped since it's noise from pydantic v2), multi-entry results
 *      are joined with newlines so toast / inline displays both render
 *      sensibly. Previous behaviour stringified the whole array as JSON,
 *      which leaked raw ``{"type":"value_error",...}`` to the user.
 *   3. ``{error, message, ...}`` / anything else — pull ``message`` then
 *      ``error``, fall back to JSON as the last resort so we don't lose
 *      debug info entirely when a backend endpoint returns a bespoke shape.
 */
function formatErrorDetail(detail: unknown, status: number): string {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry) => {
        if (typeof entry === 'string') return entry;
        if (entry && typeof entry === 'object' && 'msg' in entry) {
          const raw = String((entry as { msg?: unknown }).msg ?? '');
          return raw.replace(/^Value error,\s*/, '');
        }
        return '';
      })
      .filter(Boolean);
    if (messages.length) return messages.join('\n');
    // Fall back to JSON.stringify when the mapped/filtered array is empty —
    // e.g. a Pydantic 422 with all entries dropped after prefix-strip, or a
    // bespoke endpoint returning an array of unrecognised objects. Better
    // to leak structured detail than collapse to bare "HTTP 422".
    // Upstream Bambuddy #1303 / commit d0818327.
    if (detail.length) {
      try {
        return JSON.stringify(detail);
      } catch {
        // fall through
      }
    }
  }
  if (detail && typeof detail === 'object') {
    const d = detail as Record<string, unknown>;
    if (typeof d.message === 'string') return d.message;
    if (typeof d.error === 'string') return d.error;
    try {
      return JSON.stringify(detail);
    } catch {
      // fall through
    }
  }
  return `HTTP ${status}`;
}

/**
 * A refused backup download (`exportBackup`, `downloadLocalBackup`, both raw `fetch` for their bytes) as an
 * `ApiError`: its message is the body's `detail` — translated by the server — never the raw JSON body; its status
 * tells a caller a busy backup (409) from a failure.
 */
async function backupDownloadRefusal(response: Response): Promise<ApiError> {
  const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  const detail = body?.detail;
  const message = detail !== undefined && detail !== null ? formatErrorDetail(detail, response.status) : `HTTP ${response.status}`;
  const code = detail && typeof detail === 'object' && typeof (detail as { error?: unknown }).error === 'string'
    ? (detail as { error: string }).error : undefined;
  return new ApiError(message, response.status, code);
}

/**
 * The refusal path shared by `request()` and `sendForm()`.
 *
 * Returns only when the caller should RE-SEND the same call with `__isRetry`
 * set — the access token has just been refreshed. Every other outcome throws.
 * There is deliberately no boolean to check: a caller that forgot to branch on
 * it would swallow the failure and return `undefined` as if the request had
 * succeeded.
 *
 * ⚠️ `ApiError`, never a bare `Error`, so callers can branch on the HTTP status
 * — `useWebSocket` / `AuthContext` / `StreamOverlayPage` classify a 401/403 as
 * a definitive AUTH decision (stop) against a transient 5xx/network blip
 * (retry), and `InventoryPage` keys 404/503 handling off `err.status`.
 */
async function handleErrorResponse(response: Response, __isRetry: boolean, signal?: AbortSignal): Promise<void> {
  const error = await response.json().catch(() => ({}));
  signal?.throwIfAborted();
  const message = formatErrorDetail(error.detail, response.status);
  const code = refusalCode(error.detail);

  if (response.status === 401) {
    const refreshable = !__isRetry && REFRESH_ERROR_MESSAGES.some(m => message.includes(m));
    if (refreshable) {
      // Try to refresh once. Coalesced across concurrent 401s.
      const ok = await refreshAccessToken();
      signal?.throwIfAborted();
      if (ok) return;
      // Refresh failed (no cookie, replay detected, refresh expired, etc.)
      // — fall through to the invalidated-session path below.
    }
    const terminal =
      REFRESH_ERROR_MESSAGES.some(m => message.includes(m)) ||
      NON_REFRESHABLE_401_MESSAGES.some(m => message.includes(m));
    if (terminal) {
      setAuthToken(null);
      // Broadcast so AuthContext can clear React state and redirect to
      // /login. Before sliding-session (§18.14) this was the first line
      // of defence; after sliding-session it's the last resort — refresh
      // was already attempted and failed.
      window.dispatchEvent(
        new CustomEvent('bamdude:auth-invalidated', { detail: { reason: 'token-expired', message } }),
      );
    }
  }

  const retryAfter = response.headers.get('retry-after');
  const seconds = retryAfter === null ? NaN : Number(retryAfter);
  const retryAfterMs = Number.isFinite(seconds) && seconds >= 0
    ? seconds * 1000
    : retryAfter ? Math.max(0, Date.parse(retryAfter) - Date.now()) : undefined;
  const refusal = new ApiError(message, response.status, code, Number.isFinite(retryAfterMs) ? retryAfterMs : undefined);
  if (code === 'calibration_restore_confirmation_required' && typeof error.detail?.receipt === 'string') {
    refusal.calibrationReceipt = error.detail.receipt;
    if (Number.isSafeInteger(error.detail.duplicate_groups) && error.detail.duplicate_groups > 0) {
      refusal.duplicateGroups = error.detail.duplicate_groups;
    }
  }
  if (code === 'stale_execution_claim' && Number.isInteger(error.detail?.params?.archive) && error.detail.params.archive > 0) {
    refusal.archiveId = error.detail.params.archive;
  }
  if (code === 'active_claim' && Number.isInteger(error.detail?.printer_id) && error.detail.printer_id > 0) {
    refusal.printerId = error.detail.printer_id;
  }
  if (code === 'record_already_open' && Number.isInteger(error.detail?.record_id) && error.detail.record_id > 0) {
    refusal.recordId = error.detail.record_id;
  }
  if (code === 'item_identity_taken' && Number.isInteger(error.detail?.item_id) && error.detail.item_id > 0) {
    refusal.itemId = error.detail.item_id;
  }
  if (code === 'not_enough_stock' && typeof error.detail?.available === 'number' && Number.isFinite(error.detail.available)) {
    refusal.available = { quantity: error.detail.available, unit: typeof error.detail.unit === 'string' ? error.detail.unit : '' };
  }
  const refs = refusalRefs(error.detail);
  if (refs) refusal.refs = refs;
  const jobs = refusalJobs(error.detail);
  if (jobs) refusal.jobs = jobs;
  const reasons = refusalReasons(error.detail);
  if (reasons) refusal.reasons = reasons;
  const detail = error.detail && typeof error.detail === 'object' && !Array.isArray(error.detail) ? error.detail : null;
  if (detail && typeof detail.reason === 'string') refusal.reason = detail.reason;
  if ((code === 'spool_created_not_bound' || code === 'tag_already_linked') && Number.isSafeInteger(detail?.spool_id) && detail.spool_id > 0) {
    refusal.spoolId = detail.spool_id;
  }
  if (code === 'cloud_edit_refused') {
    refusal.restoredSettingId =
      typeof detail?.restored_setting_id === 'string' && detail.restored_setting_id ? detail.restored_setting_id : null;
    refusal.lostToken = typeof detail?.lost_token === 'string' && detail.lost_token ? detail.lost_token : null;
    if (Array.isArray(detail?.references_left_behind)) {
      refusal.referencesLeftBehind = (detail.references_left_behind as unknown[]).filter(
        (place): place is string => typeof place === 'string',
      );
    }
  }
  if (code === 'stock_changed' && Array.isArray(detail?.rows)) {
    refusal.stockRows = (detail.rows as unknown[]).flatMap((entry): StockChangedRow[] => {
      if (!entry || typeof entry !== 'object') return [];
      const { kind, id, from_reserve, expected, current } = entry as Record<string, unknown>;
      if ((kind !== 'item' && kind !== 'part' && kind !== 'spare_part') || typeof id !== 'number') return [];
      if (typeof expected !== 'number' || typeof current !== 'number') return [];
      return [{ kind, id, from_reserve: from_reserve === true, expected, current }];
    });
  }
  if (code === 'sku_ambiguous' && detail?.with && typeof detail.with === 'object') {
    const { id, sku } = detail.with as Record<string, unknown>;
    if (typeof id === 'number' && typeof sku === 'string') refusal.skuWith = { id, sku };
  }
  if (code === 'sku_set_taken' && typeof detail?.sku === 'string') refusal.skuHolder = detail.sku;
  if (code?.startsWith('mixed_filament_')) {
    if (Number.isSafeInteger(detail?.slot) && detail.slot > 0) refusal.mixSlot = detail.slot;
    if (typeof detail?.field === 'string') refusal.mixField = detail.field;
  }
  if (code === 'spool_in_use' && Array.isArray(detail?.reasons)) {
    refusal.spoolInUseReasons = detail.reasons.filter((r: unknown): r is string => typeof r === 'string');
  }
  throw refusal;
}

/** The `reasons` a closed-combination refusal names -- only well-formed entries, never guessed. */
function refusalReasons(detail: unknown): ApiError['reasons'] {
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return undefined;
  const raw = (detail as Record<string, unknown>).reasons;
  if (!Array.isArray(raw)) return undefined;
  const text = (value: unknown) => (typeof value === 'string' ? value : null);
  const reasons = raw.flatMap((entry): CombinationReason[] => {
    if (!entry || typeof entry !== 'object') return [];
    const { code, group, option, part } = entry as Record<string, unknown>;
    if (code !== 'option_without_part' && code !== 'part_not_sliced') return [];
    return [{ code, group: text(group), option: text(option), part: text(part) }];
  });
  return reasons.length ? reasons : undefined;
}

/** The `jobs` list a refusal names -- only well-formed entries, never guessed. */
function refusalJobs(detail: unknown): ApiError['jobs'] {
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return undefined;
  const raw = (detail as Record<string, unknown>).jobs;
  if (!Array.isArray(raw)) return undefined;
  const jobs = raw.flatMap((entry) => {
    if (!entry || typeof entry !== 'object') return [];
    const { kind, id, reason } = entry as Record<string, unknown>;
    if (typeof kind !== 'string' || typeof id !== 'number') return [];
    return [{ kind, id, ...(typeof reason === 'string' ? { reason } : {}) }];
  });
  return jobs.length ? jobs : undefined;
}

/** The `group` / `option` (an id or a temp id) and the `customer` (an id) a refusal names;
 *  `undefined` when it names none. */
function refusalRefs(detail: unknown): ApiError['refs'] {
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return undefined;
  const d = detail as Record<string, unknown>;
  const ref = (value: unknown) =>
    (typeof value === 'number' && Number.isFinite(value)) || (typeof value === 'string' && value !== '')
      ? (value as number | string)
      : undefined;
  const group = ref(d.group);
  const option = ref(d.option);
  const customer = typeof d.customer === 'number' && Number.isInteger(d.customer) ? d.customer : undefined;
  if (group === undefined && option === undefined && customer === undefined) return undefined;
  return {
    ...(group !== undefined ? { group } : {}),
    ...(option !== undefined ? { option } : {}),
    ...(customer !== undefined ? { customer } : {}),
  };
}

/**
 * The machine code inside a refusal detail, or `undefined`.
 *
 * Two shapes are in the wild and both are canon: `{code, params, message}`
 * (filament routing and the queue-source taxonomy) and `{error, message}`
 * (everything the frontend has to branch on elsewhere). Read in that order and
 * only when the value is a string — a Pydantic 422's `detail` is an array, and
 * a bare-string detail has no code at all.
 */
function refusalCode(detail: unknown): string | undefined {
  if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return undefined;
  const d = detail as Record<string, unknown>;
  if (typeof d.code === 'string') return d.code;
  if (typeof d.error === 'string') return d.error;
  return undefined;
}

// Resolved once: it cannot change without the page being reloaded, and calling
// into Intl on every request would be noise. Empty string when the runtime has
// no zone to report, in which case the header is omitted and the server answers
// in its own timezone.
const clientTimeZone: string = (() => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
})();

async function request<T>(
  endpoint: string,
  options: RequestInit = {},
  __isRetry = false,
): Promise<T> {
  options.signal?.throwIfAborted();
  // Pre-emptive refresh: if the access token is past or within
  // REFRESH_SAFETY_MS of expiry, await a refresh BEFORE issuing the request
  // so it goes out with a fresh token. Avoids the 401 burst that sprays the
  // browser network panel when 20+ parallel queries fire on tab-refocus
  // after a long idle. Coalesced across concurrent callers via
  // ``refreshAccessTokenPromise`` so one /auth/refresh covers them all.
  // Skipped on retry (the reactive path already handled it) and when the
  // proactive timer just fired but hadn't completed yet (the timer's own
  // call coalesces with this one).
  if (authToken && !__isRetry && isTokenNearExpiry()) {
    await refreshAccessToken();
    options.signal?.throwIfAborted();
  }

  const interfaceLanguage = getInterfaceLanguage();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    // Whose "today" the server should answer with. Anything the server does on
    // its own schedule keeps using the deployment's TZ; this only covers the
    // question a person is asking right now, so "today's energy" on screen
    // means the day the person reading it is having. Sent on every call rather
    // than per-endpoint — the alternative is remembering to thread it through
    // each new query, which is the kind of thing that gets remembered for the
    // first three.
    ...(clientTimeZone ? { 'X-Client-Timezone': clientTimeZone } : {}),
    // The interface language this browser's person chose, so a refusal comes
    // back in it; without a choice the server answers in the system language.
    ...(interfaceLanguage ? { 'X-BamDude-Language': interfaceLanguage } : {}),
    ...options.headers as Record<string, string>,
  };

  // Add auth token if available
  if (authToken) {
    headers['Authorization'] = `Bearer ${authToken}`;
  }

  const response = await fetch(`${API_BASE}${endpoint}`, {
    ...options,
    cache: 'no-store', // Prevent browser caching of API responses
    // credentials: 'include' lets the refresh cookie flow on any auth-path
    // request the browser happens to make (logout, /auth/me, etc.) and is
    // the prerequisite for /auth/refresh to see the cookie when we retry.
    // Safe on other endpoints — there's no non-auth cookie for the app
    // that we'd care about leaking.
    credentials: 'include',
    headers,
  });

  if (!response.ok) {
    // Either throws, or says "refreshed — send it again".
    options.signal?.throwIfAborted();
    await handleErrorResponse(response, __isRetry, options.signal ?? undefined);
    options.signal?.throwIfAborted();
    return request<T>(endpoint, options, true);
  }

  // Handle empty responses (204 No Content, etc.)
  options.signal?.throwIfAborted();
  const contentLength = response.headers.get('content-length');
  if (response.status === 204 || contentLength === '0') {
    return undefined as T;
  }

  const data = await response.json();
  options.signal?.throwIfAborted();
  return data as T;
}

// Printer types
/** A place on the farm. Distinct from spool storage, which is a different table. */
export interface PrinterLocation {
  id: number;
  name: string;
  parent_id: number | null;
  /** Resolved by the backend on every read. Never stored, so renaming a parent
   *  cannot leave a stale copy behind. */
  path: string;
}

export interface PrinterLocationListItem extends PrinterLocation {
  /** A root is 1. Drives the indent in every picker. */
  depth: number;
  printer_count: number;
  sensor_count: number;
  queued_count: number;
}

/** A label a printer carries. Flat — a tag has no parent. */
/** One valuation of a printer: its commissioning or a revaluation (spec printer-depreciation). */
export interface PrinterValuation {
  id: number;
  /** An addition or removal is a part's price joining or leaving the printer's value. */
  kind: 'commission' | 'revaluation' | 'addition' | 'removal';
  recorded_at: string;
  /** The printer's hours when it was recorded. */
  hours_at: number;
  new_price: number | null;
  full_life_hours: number | null;
  paid_price: number | null;
  residual_value: number;
  remaining_hours: number;
  /** An addition's or removal's money; null on a commission or revaluation. */
  amount?: number | null;
  note: string | null;
  created_by_name: string | null;
  /** Only the latest valuation can be deleted. */
  deletable: boolean;
}

/** The latest valuation read at the printer's hour counter now. */
export interface PrinterDepreciationStanding {
  valuation_id: number;
  rate: number;
  residual_now: number;
  remaining_hours_now: number;
  hours_since: number;
  fully_depreciated: boolean;
}

export interface PrinterDepreciation {
  /** The rate without depreciation: before commissioning and once the printer is fully depreciated. */
  flat_rate: number | null;
  /** The printer's hours as its page shows them. */
  printer_hours: number;
  /** The hours BamDude counted itself: the floor for the hours already worked. */
  runtime_hours: number;
  standing: PrinterDepreciationStanding | null;
  /** Newest first. */
  valuations: PrinterValuation[];
}

export interface PrinterCommission {
  new_price: number;
  full_life_hours: number;
  /** Null = the printer's hours now. */
  worked_hours: number | null;
  /** Null = the residual in proportion to the hours left. */
  paid_price: number | null;
  note: string | null;
}

export interface PrinterRevaluation {
  residual_value: number;
  remaining_hours: number;
  note: string | null;
}

export interface PrinterTag {
  id: number;
  name: string;
  /** `#rrggbb` from the fixed palette, or null for the neutral chip. */
  color: string | null;
}

export interface PrinterTagListItem extends PrinterTag {
  printer_count: number;
  /** Chosen as a staggered-start group in Settings; the backend refuses to delete it while true. */
  is_stagger_group: boolean;
}

/** A camera that belongs to no printer — a room, a shelf, a dryer.
 *  NOT a printer's external camera, which is columns on the printer and
 *  replaces that printer's own camera for every consumer of its frames. */
export interface Camera {
  id: number;
  name: string;
  camera_type: 'mjpeg' | 'rtsp' | 'snapshot' | 'usb';
  /** Older servers may send these; current reads omit them. Never prefill. */
  url?: string;
  snapshot_url?: string | null;
  url_configured?: boolean;
  snapshot_url_configured?: boolean;
  source_host?: string | null;
  rotation: number;
  enabled: boolean;
  location_id: number | null;
  location_name: string | null;
}

export type CameraSecretActions = Partial<Record<'url' | 'snapshot_url', 'keep' | 'clear' | 'replace'>>;
export type CameraCreate = Omit<Camera, 'id' | 'location_name' | 'url_configured' | 'snapshot_url_configured' | 'source_host'> & {
  url: string;
  snapshot_url: string | null;
  secret_actions?: CameraSecretActions;
};
export type CameraUpdate = Partial<CameraCreate>;

/** `printers.camera_light_auto`: the per-printer answer, or defer to the farm's toggle. */
export type CameraLightPolicy = 'inherit' | 'on' | 'off';

export interface UsbCameraListing {
  cameras: { device: string; name: string }[];
  configured_devices_found: Record<number, boolean>;
}

export interface Printer {
  id: number;
  name: string;
  serial_number: string;
  ip_address: string;
  // Redacted for callers without printers:update (Viewers / read-scoped API
  // keys) — the backend omits the MQTT credential from GET /printers responses
  // so it can't be harvested to bypass RBAC (upstream 8283b175 / 9a432f00).
  access_code?: string;
  model: string | null;
  // The place this printer stands in. An object, not a name: renaming a
  // location changes it everywhere at once because everything points at the id.
  location: PrinterLocation | null;
  location_id: number | null;
  // Labels, resolved. Objects for display; `tag_ids` is what a form posts back.
  tags: PrinterTag[];
  tag_ids: number[];
  nozzle_count: number;  // 1 or 2, auto-detected from MQTT
  is_active: boolean;
  // Soft-retire (#archived): archived printers are hidden from the whole app +
  mqtt_recording?: boolean;
  // MQTT while their print history is kept. Independent from is_active
  // (Maintenance Mode). GET /printers/ excludes them unless include_archived.
  archived: boolean;
  archived_at: string | null;
  cleanup_after_print: boolean;
  mqtt_connection_timeout: number;
  /** Wear cost per printing hour; null or 0 = off. Older servers omit it. */
  wear_cost_per_hour?: number | null;
  /** Place in the AutoQueue printer order when it is "priority" (upstream #2915): lowest first, null last. */
  dispatch_priority?: number | null;
  /** WLED preset mapping (N02); older servers omit it. */
  wled_config?: WLEDConfig | null;
  external_camera_url?: string | null; // Write-only in current servers.
  external_camera_url_configured?: boolean;
  external_camera_snapshot_url_configured?: boolean;
  external_camera_host?: string | null;
  external_camera_type: string | null;  // "mjpeg", "rtsp", "snapshot"
  external_camera_enabled: boolean;
  external_camera_snapshot_url?: string | null;  // optional single-frame override (#1177)
  camera_rotation: number;  // 0, 90, 180, 270 degrees
  // Chamber light for the camera: defer to the farm setting, or decide here
  camera_light_auto: CameraLightPolicy;
  plate_detection_enabled: boolean;  // Check plate before print
  plate_detection_roi?: PlateDetectionROI;
  plate_detection_polygon?: PlatePoint[] | null;  // ROI for plate detection
  stagger_interval_minutes: number;  // Per-printer stagger interval override (0 = system default)
  /** Its own load in the staggered-start groups; null = its model's number, else the default. */
  stagger_load: number | null;
  swap_mode_enabled: boolean;  // Automatic plate swapper (models with a swap profile)
  swap_profile: string | null;  // Active swap-mode variant (see /macros/swap-profiles)
  require_plate_clear: boolean;  // Require plate-clear confirmation before next queued print
  // A swap printer's plate changer (upstream #3575): counted and shown in Swap mode only; null capacity counts nothing.
  plate_capacity: number | null;
  plates_remaining: number | null;
  plate_changer_show_count: boolean;  // the count on the printer card; an empty changer shows regardless
  /** The count could not be booked: the server reads the changer as empty until it is reset, whatever the count. */
  plates_count_unknown?: boolean;
  ams_policies: AmsPolicies;     // What this printer may be TOLD about its manually assigned slots
  created_at: string;
  updated_at: string;
}

export interface HMSError {
  code: string;
  attr: number;  // Attribute value for constructing wiki URL
  module: number;
  severity: number;  // 1=fatal, 2=serious, 3=common, 4=info
  actions?: string[];  // User-facing action keys from the HMS catalog (e.g. "RESUME_PRINTING")
  job_id?: string | null;  // subtask_id snapshot echoed back by HMS-aware commands
  // Canonical hex identifier the firmware matches against — 8 chars for print_error
  // faults, 16 chars for hms[]-array faults. Sent back as HmsActionBody.print_error so
  // we don't truncate the 64-bit identifier into the silent-rejection short code (#1830).
  full_code?: string;
}

export interface HMSActionBody {
  print_error: string;  // full_code echoed back (8 or 16 hex chars)
  action: string;  // one of the HMSAction values
  job_id: string | null;  // subtask_id snapshot, optional
}

// AMS backup-compatibility emulation: a manually assigned slot can be
// ADVERTISED to the printer under a different profile so the firmware groups it
// with its peers for auto-refill. The policy says how far the advertised
// profile may drift from the real spool.
export interface BackupCompatibilityPolicy {
  normalize_color: boolean;
  canonical_color_rgba: string;  // RRGGBBFF, opaque
  generic_base_material: boolean;
}

export interface AmsPolicies {
  backup_compatibility: BackupCompatibilityPolicy;
  auto_stock_spool?: AutoStockSpoolPolicy;
}

export interface StockSpoolGroup {
  material: string;
  rgba: string;
  brand: string;
  subtype: string;
  filament_family_id: string;
  label_weight: number;
}

export interface AutoStockSpoolPolicy {
  enabled: boolean;
  group: StockSpoolGroup | null;
}

export const DEFAULT_AUTO_STOCK_SPOOL: AutoStockSpoolPolicy = { enabled: false, group: null };

export const DEFAULT_BACKUP_COMPATIBILITY: BackupCompatibilityPolicy = {
  normalize_color: false,
  canonical_color_rgba: '000000FF',
  generic_base_material: false,
};

/** One slot in the bulk re-advertise preview / result. */
export interface BackupCompatibilityApplyRow {
  ams_id: number;
  tray_id: number;
  slot: string;
  source: 'internal' | 'spoolman';
  spool: string;
  actual: { tray_info_idx: string; tray_type: string; tray_color: string; cols: string[]; setting_id: string };
  advertised: { tray_info_idx: string; tray_type: string; tray_color: string; cols: string[]; setting_id: string };
  // 'revert' — the policy no longer projects this slot, but it was advertised
  // before, so the ACTUAL plan is re-published and the overlay forgets it.
  action: 'apply' | 'revert' | 'skip';
  reasons: string[];
  published: boolean | null;
  kprofile: 'applied' | 'kept' | 'skipped' | null;
}

export interface BackupCompatibilityApplyResult {
  dry_run: boolean;
  rows: BackupCompatibilityApplyRow[];
  applied: number;
  skipped: number;
  would_apply?: number;
  /** The walk could not read Spoolman: the rows are HALF the farm, not all of it. */
  spoolman_unavailable?: boolean;
}

/** The spool BEHIND an advertised profile (backup-compatibility emulation). Present only while the printer echoes what we advertised. */
export interface AmsTrayActual {
  tray_color: string | null;
  tray_type: string | null;
  tray_info_idx: string | null;
  cols?: string[];
}

export interface AMSTray {
  id: number;
  tray_color: string | null;
  tray_type: string | null;
  routing_type?: string | null;
  tray_sub_brands: string | null;  // Full name like "PLA Basic", "PETG HF"
  tray_id_name: string | null;  // Bambu filament ID like "A00-Y2" (can decode to color)
  tray_info_idx: string | null;  // Filament preset ID like "GFA00" - maps to cloud setting_id
  remain: number;
  // Every colour this spool carries; a single-colour spool gets a one-item list,
  // so there is only one shape to handle. Hex WITHOUT the leading '#'.
  cols?: string[];
  // BambuStudio's DevFilaColorType. ⚠️ 0 = MULTI, 1 = GRADIENT, 2 = SINGLE —
  // the numbering is not what the names suggest, so 0 does NOT mean "none".
  // ⚠️ And the drawing rule inverts them again: MULTI blends first→last, while
  // everything else with more than one colour draws equal bands. Copied from
  // AMSItem.cpp rather than reasoned about.
  ctype?: number | null;
  k: number | null;  // Pressure advance value (from tray or K-profile lookup)
  cali_idx: number | null;  // Calibration index for K-profile lookup
  tag_uid: string | null;  // RFID tag UID (any tag)
  tray_uuid: string | null;  // Bambu Lab spool UUID (32-char hex, only valid for Bambu Lab spools)
  nozzle_temp_min: number | null;  // Min nozzle temperature
  nozzle_temp_max: number | null;  // Max nozzle temperature
  drying_temp: number | null;      // RFID-recommended drying temp
  drying_time: number | null;      // RFID-recommended drying time (hours)
  state: number | null;            // AMS tray state: 9=empty, 10=spool present not loaded, 11=loaded
  exists?: boolean | null;         // Firmware tray_exist_bits: spool physically present (non-RFID → "?" not "Empty")
  // The real spool while the slot advertises a different profile; null/absent
  // whenever nothing is masked. Everything that reasons about the SPOOL reads
  // it; everything that reasons about the FIRMWARE keeps reading the live
  // fields above, because the firmware only ever sees what we advertised.
  actual?: AmsTrayActual | null;
}

export interface AMSUnit {
  id: number;
  humidity: number | null;
  temp: number | null;
  is_ams_ht: boolean;  // True for AMS-HT (single spool), False for regular AMS (4 spools)
  tray: AMSTray[];
  serial_number: string;  // AMS unit serial number (from MQTT sn field)
  sw_ver: string;         // AMS firmware version (from get_version info.module ams/* entry)
  dry_time: number;       // Minutes remaining (0 = not drying, >0 = drying active)
  dry_countdown_stalled?: boolean; // The timer is held but not running (a parked command) — read via utils/amsDrying
  dry_status: number;     // 0=Off, 1=Checking, 2=Drying, 3=Cooling, 4=Stopping, 5=Error
  dry_sub_status: number; // 0=Off, 1=Heating, 2=Dehumidify
  dry_sf_reason: number[]; // Cannot-dry reasons (1=InsufficientPower, 8=NeedPluginPower)
  dry_target_temp: number | null; // Active-cycle target °C (Bambu doesn't echo this)
  dry_filament: string | null;    // Active-cycle filament name we sent
  dry_duration_hours?: number | null; // Active-cycle length we sent; null when unknown (started at the printer, or before a restart)
  module_type: string;    // "ams", "n3f", "n3s"
  // Studio's DevAmsType (utils/trayIds.AmsType): 1 AMS, 2 Lite, 3 AMS 2 Pro,
  // 4 AMS-HT, 5 A2L Lite, 6 AMS 3H, 7 AMS 3P. Null when never reported.
  ams_type?: number | null;
  slot_count?: number;       // slots the unit reported (a rack AMS: one per PrintTool)
  is_rack_ams?: boolean;     // AMS 3H / AMS 3P
  drying_zones?: AMSDryingZone[]; // rack AMS only
  /** A rack AMS with its dryer — an AMS 3H's two-slot zone, an AMS 3P's P3C "ht" module. */
  rack_dryer?: boolean;
  /** A rack AMS's dryer: the slots it heats (empty until reported), its humidity (%) and
   *  its zone's temperature. Null for a unit that dries as a whole or cannot dry. */
  dryer_slots?: number[] | null;
  dryer_humidity?: number | null;
  dryer_temp?: number | null;
}

/** One tray of an AMS dryer and what it should be dried at (upstream #3892). */
export interface DryingPlanTray {
  slot: number;  // 0-based slot in the unit
  material: string | null;  // null for an empty slot
  filament_id: string | null;
  name: string | null;  // Bambu Studio's preset name, else the tray's own
  filament: string | null;
  source: 'studio' | 'tag' | 'material' | null;  // null: no settings, not counted
  temp: number | null;
  hours: number | null;
  fully_dryable: boolean | null;  // null when unknown
  heat_distortion_temp: number | null;
  opted_out: boolean;
  limiting: boolean;  // set the plan's temperature
  longest: boolean;  // set the plan's time
  /** The printer reports the slot empty; the inventory spool assigned to it
   *  (put in without feeding the filament) was planned instead. */
  assigned_not_loaded: boolean;
  /** A rack AMS slot the printer reports empty whose filament is fed to the
   *  same hotend through its bypass inlet: planned from that external input. */
  bypass: boolean;
}

/** What an AMS dryer should dry at, from GET .../ams/{ams_id}/drying-plan:
 *  the plan auto-drying also starts from; the popover only shows it. */
export interface DryingPlan {
  printer_id: number;
  ams_id: number;
  dryer: string;  // "n3f", "n3s", "n10a", "n11a"
  printing: boolean;
  dryer_slots: number[] | null;  // null: the dryer heats the whole unit
  temp: number | null;
  hours: number | null;
  filament: string | null;
  inlet_safe_temp: number | null;
  pull_out_slots: number[];
  limiting_slots: number[];
  longest_slots: number[];
  trays: DryingPlanTray[];
}

/** One tray's slot commands on a direct rack (`services/direct_rack_actions`): what it takes now, and why not. */
export interface RackSlotAction {
  tray: number;
  print_tool: number | null;
  can_load: boolean;
  can_unload: boolean;
  can_read: boolean;
  load_refusal: string | null;
  unload_refusal: string | null;
  read_refusal: string | null;
}

/** A direct rack's running filament change (Bambu Studio's `BuilderFilamentChangeStatus`). */
export interface FilamentChangeStatus {
  trays: number[];
  tray: number | null;
  step: number | null;
  /** The hand step it waits for: pull_slot / pull_hotend / push_hotend / push_slot. */
  prompt: string | null;
  prompt_number: number | null;
  can_retry: boolean;
  can_stop: boolean;
}

/** One drying zone of a rack AMS (Studio's DevAmsZone). */
export interface AMSDryingZone {
  zone_id: number;
  slots: number[];          // the unit's slots (0-based) in this zone
  temp: number | null;
  humidity: number | null;  // percent
  dry_status: number;
  dry_time: number;
  can_dry: boolean;         // exactly two slots
}

export interface NozzleInfo {
  nozzle_type: string;  // canonical material: "stainless_steel" / "hardened_steel" / ...
  nozzle_flow: string;  // "standard" / "high_flow" / "tpu_high_flow" / "e3d_high_flow"
  nozzle_diameter: string;  // e.g., "0.4"
}

export interface NozzleRackSlot {
  id: number;
  nozzle_type: string;
  nozzle_diameter: string;
  wear: number | null;
  stat: number | null;  // Nozzle status (e.g. mounted/docked)
  max_temp: number;
  serial_number: string;
  filament_color: string;  // RGBA hex ("00000000" = no filament)
  filament_id: string;
  filament_type: string;  // Material type (e.g. "PLA", "PETG")
  // The nozzle's own counters (BambuStudio's "Used time" / "Switch Count");
  // null when the firmware does not report them.
  print_time_s?: number | null;  // seconds printed ("p_t")
  switch_count?: number | null;  // times switched into use ("c_t")
  // A direct-connected rack (H3C, P3C); null elsewhere.
  addr_id?: number | null;       // the dock 0..N-1
  print_tool?: number | null;    // addr_id + 1, as a person reads it
  current_temp?: number | null;  // this hotend's own temperature
  target_temp?: number | null;
  temp_status?: number | null;   // 0 idle, 1 heating, 2 keeping, 3 cooling
  bind_ams?: number[] | null;    // sub-AMS units bound to this hotend
}

export interface PrintOptions {
  // Core AI detectors
  spaghetti_detector: boolean;
  print_halt: boolean;
  halt_print_sensitivity: string;  // "low", "medium", "high" - spaghetti sensitivity
  first_layer_inspector: boolean;
  printing_monitor: boolean;
  buildplate_marker_detector: boolean;
  allow_skip_parts: boolean;
  // Additional AI detectors (decoded from cfg bitmask)
  nozzle_clumping_detector: boolean;
  nozzle_clumping_sensitivity: string;  // "low", "medium", "high"
  pileup_detector: boolean;
  pileup_sensitivity: string;  // "low", "medium", "high"
  airprint_detector: boolean;
  airprint_sensitivity: string;  // "low", "medium", "high"
  auto_recovery_step_loss: boolean;
  filament_tangle_detect: boolean;
}

export interface FilaSwitchState {
  installed: boolean;
  // BambuStudio's DevFilaSwitch::IsReady: installed AND every AMS sits on an
  // inlet. Until the operator binds each AMS on the printer's Manual AMS Setup
  // screen the switch cannot route a load.
  ready?: boolean;
  // Raw wire arrays, ordered **In-B first, then In-A** (BambuStudio's SwitchPos
  // enum). in[] values are snow-encoded (bits 8-15 = AMS id, bits 0-7 = slot,
  // -1 = empty); out[] values are the extruder each *outlet* terminates at, or
  // 0xE when unset. Neither array says which inlet is currently routed to which
  // outlet — that pairing is not reported. For per-AMS side information use
  // PrinterStatus.ams_switch_inlet instead.
  in_slots: number[];
  out_extruders: number[];
  stat: number;
  info: number;
}

// Which FTS inlet an AMS is plumbed into.
export type FtsInlet = 'A' | 'B';

// Which AMS slot one hotend is fed from (upstream 9500c046). ams_id/slot_id are
// null when the hotend is fed from nothing. Keyed by extruder id ('0' = right,
// '1' = left). tray_now cannot answer this: it is one value for the whole
// printer, so on a dual-nozzle machine it names only one of two loaded hotends.
// The slicer's Filament Track Switch inputs for one plate, read from the 3MF
// (backend services/track_switch_plan.py); the print dialog's inlet
// recommendation (utils/ftsArrangement.ts) runs on it. Null when the file
// does not carry it.
export interface TrackSwitchPlan {
  /** Inlet group per 0-based filament id. */
  optimal_assignment: number[];
  /** 0-based filament ids in change order. */
  filament_sequence: number[];
  nozzle_sequence: number[];
  /** Nozzle id → logical extruder id (0-based). */
  nozzles: { id: number; extruder_id: number }[];
  load_time: number;
  unload_time: number;
}

export interface ExtruderSlot {
  ams_id: number | null;
  slot_id: number | null;
  has_filament: boolean;
}

// Scheduled AMS drying — mirrors backend/app/schemas/scheduled_drying.py.
export interface ScheduledDryingRun {
  id: number;
  printer_id: number;
  ams_id: number;
  temp: number;
  duration_hours: number;
  filament: string;
  rotate_tray: boolean;
  schedule_id: number | null;
  start_after: string | null;
  latest_start: string | null;
  status: 'pending' | 'running' | 'completed' | 'cancelled' | 'failed' | 'skipped';
  reason: string | null;
  detail: string | null;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface DryingSchedule {
  id: number;
  printer_id: number;
  ams_id: number;
  temp: number;
  duration_hours: number;
  filament: string;
  rotate_tray: boolean;
  start_time: string;
  weekdays: number;
  latest_start: string | null;
  enabled: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface DryingScheduleList {
  server_timezone: string;
  schedules: DryingSchedule[];
}

export type DryingScheduleInput = Omit<DryingSchedule, 'id' | 'created_at' | 'updated_at'>;

export interface ScheduledDryingInput {
  printer_id: number;
  ams_id: number;
  temp: number;
  duration_hours: number;
  filament: string;
  rotate_tray: boolean;
  start_after: string | null;
}

export interface AirductFan {
  part_id: number;      // BambuStudio AIR_FUN index: 2 / 10 = the two aux fans, 3 = chamber/exhaust
  speed: number;        // 0-100 %
  range_start: number;
  range_end: number;
  // What the active airduct mode does with this fan — BambuStudio's own three
  // outcomes: 'ctrl' the user may set a speed, 'off' the mode forces it off,
  // 'auto' the firmware drives it. 'off' and 'auto' are different answers for
  // whoever is looking: one you can change by changing the mode, one you cannot.
  control?: 'ctrl' | 'off' | 'auto';
  // True only for 'ctrl'. Kept because the write path asks this narrower
  // question, and older responses carry it alone.
  controllable: boolean;
  // i18n key under printers.fans.* when BambuStudio's own name is one we
  // recognise; otherwise null and `label` carries that name verbatim.
  label_key: string | null;
  label: string | null;
}

/** Printer storage: what exists, what the browser opens, where a print may go. */
export type PrinterStorage = 'external' | 'internal';

/** How much a printer listing proves: see GET /printers/{id}/files. */
export type PrinterListingStatus = 'complete' | 'missing' | 'unreadable' | 'unavailable' | 'slow';

// A download prepared on the server (G10 D). The job is created once and polled;
// its result is saved by the browser itself from a one-time URL — no Blob.
export type DownloadJobPhase = 'queued' | 'preparing' | 'cancelling' | 'ready' | 'failed' | 'cancelled' | 'expired';
/** Why a whole job ended without a result — a code the UI words, never a sentence. */
export type DownloadJobError =
  | 'authority_lost'
  | 'limit_exceeded'
  | 'insufficient_storage'
  | 'time_limit'
  | 'nothing_downloaded'
  | 'interrupted'
  | 'cleanup_incomplete'
  | 'internal';
export interface DownloadJobFailure {
  name: string;
  /** The transfer's outcome for this file: `not_readable`, `unavailable`, `stalled`, … or `not_attempted`. */
  status: string;
  reason?: string | null;
}
export interface DownloadJob {
  job_id: string;
  kind: 'printer' | 'archive' | 'support';
  phase: DownloadJobPhase;
  as_zip: boolean;
  filename: string;
  requested: number;
  succeeded: number;
  failed: number;
  bytes_received: number;
  bytes_expected: number | null;
  current: string | null;
  /** Ready, but some files could not be read: the user confirms before taking the rest. */
  partial: boolean;
  failures: DownloadJobFailure[];
  error: DownloadJobError | null;
  size: number | null;
  expires_in: number | null;
}
export interface DownloadUrl {
  url: string;
  expires_in: number;
}
export const DOWNLOAD_JOB_TERMINAL: readonly DownloadJobPhase[] = ['ready', 'failed', 'cancelled', 'expired'];

export type MediaSourceStatus = 'ok' | 'empty' | 'forbidden' | 'unsupported' | 'unavailable' | 'slow' | 'no_printer';
export interface ArchiveLocalVideo {
  asset: string;
  name: string;
  size: number;
  /** A video the editor saved beside the one the archive shows. */
  variant?: boolean;
}

export type TimelapseEditPhase =
  | 'queued'
  | 'encoding'
  | 'publishing'
  | 'cancelling'
  | 'done'
  | 'failed'
  | 'cancelled';
export const TIMELAPSE_EDIT_TERMINAL: TimelapseEditPhase[] = ['done', 'failed', 'cancelled'];
/** One background edit of an archive's video. `progress` reaches 1 only when the result is published. */
export interface TimelapseEditJob {
  job_id: string;
  phase: TimelapseEditPhase;
  progress: number;
  /** A code, never a sentence. */
  error: string | null;
  save_mode: 'replace' | 'new';
  result: { asset_uuid: string | null; save_mode: 'replace' | 'new' } | null;
}
export interface ArchiveRemoteVideo {
  printer_id: number;
  storage: PrinterStorage;
  path: string;
  name: string;
  size: number | null;
  mtime: string | null;
  /** `exact` — an instant; `unconfirmed` — the printer's wall clock, zone unknown; `unknown` — no time at all. */
  time_basis: 'exact' | 'unconfirmed' | 'unknown';
  /** null — the time is not known well enough to say. */
  overlap: boolean | null;
  /** The overlap was computed with the operator's own clock offset. */
  assumed: boolean;
}
export interface ArchiveMediaSources {
  archive_id: number;
  window: { from: string; to: string; margin_minutes: number } | null;
  offset_minutes: number | null;
  printer_id: number | null;
  local: { status: 'ok' | 'empty'; items: ArchiveLocalVideo[] };
  timelapse: { status: MediaSourceStatus; items: ArchiveRemoteVideo[] };
  camera: { status: MediaSourceStatus; items: ArchiveRemoteVideo[] };
}

/** The two catalogues internal storage serves. ⚠️ On the card these are
 *  directories, not catalogues — there the path says which is meant. */
export type PrinterFileType = 'model' | 'timelapse';

export interface StorageCapability {
  storages: PrinterStorage[];
  can_browse_internal: boolean;
  card_state: number;
  default_storage: PrinterStorage;
  /** null when no print can be sent at all; `reason` says why. */
  print_target: PrinterStorage | null;
  reason: 'no_card_no_internal' | 'card_unusable' | null;
}

/** Where a timelapse is recorded. Mirrors the backend `TimelapseStorage`. */
export type TimelapseStorage = 'internal' | 'external';

/** The three working modes a Panda Breath takes, as its firmware names them. */
export type PandaBreathMode = 'auto mode' | 'power on' | 'filament drying';

/** What a BIQU Panda Breath last reported (upstream #1466). Mirrors the backend `PandaBreathState`. */
export interface PandaBreathState {
  device_id: string;
  online: boolean | null;
  chamber_temp: number | null;
  target_temp: number | null;
  work_on: boolean | null;
  mode: string | null;
  filament_drying_mode: string | null;
  drying_running: boolean | null;
  drying_remaining_min: number | null;
}

/** Exactly one change per command. */
export type PandaBreathCommand =
  | { work_on: boolean }
  | { mode: PandaBreathMode }
  | { target_temp: number };

/** Settings: the heaters heard on the broker; a printer is named only inside the caller's scope. */
export interface PandaBreathStatus {
  enabled: boolean;
  connected: boolean;
  devices: (PandaBreathState & { bound: boolean; printer_id: number | null; printer_name: string | null })[];
}

/** A queue job heating the printer before its start (upstream #3839). Times are ISO UTC. No job name: the
 * status names a job only by its bound run's archive, and the run is bound after this stage. */
export interface QueuePreheat {
  queue_item_id: number | null;
  created_by_id?: number | null;
  stage: 'preheat' | 'soak';
  bed_target: number;
  /** 0 when the job wants no chamber temperature. */
  chamber_target: number;
  /** The chamber target is waited for (the printer has a sensor). */
  chamber_measured: boolean;
  started_at: string;
  wait_ends_at: string | null;
  soak_seconds: number;
  soak_ends_at: string | null;
  /** The wait ended at the limit before the targets were reached. */
  timed_out: boolean;
  bed_reached: number | null;
  chamber_reached: number | null;
}

/** A print whose preheat ran out of time and went anyway (upstream #3839), kept on its archive. */
export interface PreheatNote {
  kind: 'max_wait';
  waited_seconds: number;
  bed: number;
  bed_target: number;
  chamber: number | null;
  chamber_target: number;
}

export interface PrinterStatus {
  id: number;
  name: string;
  effective_model: string | null;
  connected: boolean;
  state: string | null;
  current_print: string | null;
  subtask_name: string | null;
  current_archive_id: number | null;
  /** False for a calibration print's run — no archive entry: the card asks no plates, offers no copy,
   * links no archive. Null/absent with no id. */
  current_run_listed?: boolean | null;
  current_plate_id: number | null;
  gcode_file: string | null;
  progress: number | null;
  remaining_time: number | null;
  layer_num: number | null;
  total_layers: number | null;
  total_layers_source?: 'mqtt' | 'file' | 'unknown';
  /** The next pause the slicer put into the running print. `minutes` is an
   *  estimate the server gives only at Standard speed for a file with time
   *  markers; absent/null when nothing is known — never computed here. */
  next_pause?: { layer: number; minutes: number | null } | null;
  temperatures: {
    bed?: number;
    bed_target?: number;
    bed_heating?: boolean;  // Actual heater state from MQTT
    nozzle?: number;
    nozzle_target?: number;
    nozzle_heating?: boolean;  // Actual heater state from MQTT
    nozzle_2?: number;  // Second nozzle for H2 series (dual nozzle)
    nozzle_2_target?: number;
    nozzle_2_heating?: boolean;  // Actual heater state from MQTT
    chamber?: number;
    chamber_target?: number;
    chamber_heating?: boolean;  // Actual heater state from MQTT
  } | null;
  cover_url: string | null;
  hms_errors: HMSError[];
  // Stack entries the operator hid on this printer until the printer drops
  // them — excluded from hms_errors, listed here so the modal can un-hide.
  hms_muted?: HMSError[];
  // Pause classification (RUNNING→PAUSE edge, see hms_errors.classify_pause_reason).
  // pause_reason: normalised key for routing — 'user' | 'filament_runout' |
  //   'door_open' | 'presence_check' | 'file_pause_command' |
  //   'ai_first_layer_defect' | 'ai_spaghetti' | 'foreign_object' |
  //   'plate_objects' | 'hms_other' | 'unknown'. Null when not paused or pre-edge.
  // pause_reason_label: operator-facing copy (precise HMS description or generic label).
  // pause_started_at: epoch seconds at which the pause began — drives the live
  //   "Paused N min" counter and survives F5.
  pause_reason: string | null;
  pause_reason_label: string | null;
  pause_started_at: number | null;
  ams: AMSUnit[];
  ams_exists: boolean;
  vt_tray: AMSTray[];  // Virtual tray / external spool(s)
  sdcard: boolean;  // SD card inserted
  // Which media this printer has and where a print may go — one composed answer
  // from the backend so the file browser and the dispatcher cannot disagree.
  storage_capability: StorageCapability;
  store_to_sdcard: boolean;  // Store sent files on SD card
  timelapse: boolean;  // Timelapse recording active
  ipcam: boolean;  // Live view enabled
  wifi_signal: number | null;  // WiFi signal strength in dBm
  wired_network: boolean;  // Ethernet connection detected
  door_open: boolean;  // Enclosure door open (backend parses X1 family via home_flag, others via stat)
  nozzles: NozzleInfo[];  // Nozzle hardware info (index 0=left/primary, 1=right)
  nozzle_rack: NozzleRackSlot[];  // H2C 6-nozzle tool-changer rack
  print_options: PrintOptions | null;  // AI detection and print options
  // Calibration stage tracking
  stg_cur: number;  // Current stage number (-1 = not calibrating)
  stg_cur_name: string | null;  // Human-readable current stage name
  stg: number[];  // List of stage numbers in calibration sequence
  stg_names?: string[];  // Human-readable name per entry in `stg` (parallel) — drives the calibration flow
  // Air-duct mode (0=cooling, 1=heating, 2=exhaust, 3=full cooling).
  // -1 is the old protocol, where there is no mode to choose — BambuStudio
  // stamps that value itself when it converts an older printer to look new.
  airduct_mode: number;
  // Print speed level (1=silent, 2=standard, 3=sport, 4=ludicrous)
  speed_level: number;
  // Chamber light on/off
  chamber_light: boolean;
  // Whether the printer has a light BamDude can switch (it reported a
  // chamber_light node); false until the first report of a connection
  has_chamber_light?: boolean;
  // Active extruder for dual nozzle (0=right, 1=left)
  active_extruder: number;
  // AMS mapping - which AMS is connected to which nozzle
  // Format: [ams_id_for_nozzle0, ams_id_for_nozzle1, ...] where -1 means no AMS
  ams_mapping: number[];
  // Per-AMS extruder mapping - extracted from each AMS unit's info field
  // Format: {ams_id: extruder_id} where extruder 0=right, 1=left
  // Note: JSON keys are always strings
  ams_extruder_map: Record<string, number>;
  // Filament Track Switch accessory — null when not installed. When present,
  // AMS slots aren't tied to a specific extruder; the FTS routes any slot to
  // either extruder, so per-extruder slot filtering must be skipped. Upstream
  // Bambuddy #1162.
  fila_switch: FilaSwitchState | null;
  fila_switch_pending_confirmation?: boolean;
  // Per-AMS FTS inlet binding, {ams_id: 'A' | 'B'}, as set on the printer's
  // "Manual AMS Setup" screen. Empty unless a switch is installed. An AMS with
  // an entry here reaches BOTH nozzles through the switch, which is why it has
  // no ams_extruder_map entry and must not be badged left or right.
  ams_switch_inlet?: Record<string, FtsInlet>;
  // Which AMS slot each hotend is fed from. Empty on printers that do not
  // report device.extruder.info.
  extruder_slots?: Record<string, ExtruderSlot>;
  // BambuStudio ams_preload_version (fun2 bits 21-22); null until reported.
  ams_preload_version?: number | null;
  // Currently loaded tray (global tray ID, 255 = no filament loaded, 254 = external spool)
  tray_now: number;
  // A direct-connected nozzle rack (H3C, P3C): one toolhead, rack_size PrintTools.
  direct_rack?: boolean;
  rack_size?: number;
  /** A direct rack: tray_now 255 is PrintTool 1's input (the toolhead's snow said so), not "nothing". */
  direct_rack_input_loaded?: boolean;
  /**
   * A direct rack: each tray's load / unload / RFID verdict (Bambu Studio's per-tray
   * rule, `services/direct_rack_actions`) — the backend refuses by the same answer.
   */
  rack_slot_actions?: RackSlotAction[];
  /** A direct rack: the trays an Unload all takes now, or its refusal code (`direct_rack_actions.unload_all`). */
  rack_unload_all?: { trays: number[]; refusal: string | null } | null;
  /** A direct rack's running filament change: its trays, the hand step it waits for, its two buttons. */
  filament_change?: FilamentChangeStatus | null;
  // Runout / filament-replacement guidance. Populated only while PAUSED.
  // Global tray IDs (ams_id*4+slot, 128-135 = AMS-HT, 254 = external), matching
  // the same numbering as tray_now so the AMS graphic can highlight them.
  //   expected_tray = the slot the firmware now expects filament in (null = idle,
  //                   not paused, or unresolvable → "check the printer").
  //   previous_tray = the slot that ran out (null = unknown).
  expected_tray: number | null;
  previous_tray: number | null;
  // AMS status for filament change tracking (0=idle, 1=filament_change, 2=rfid_identifying, 3=assist, 4=calibration)
  ams_status_main: number;
  // AMS sub-status for filament change step (when main=1): 4=retraction, 6=load verification, 7=purge
  ams_status_sub: number;
  // mc_print_sub_stage - filament change step indicator used by OrcaSlicer/BambuStudio
  mc_print_sub_stage: number;
  // Timestamp of last AMS data update (for RFID refresh detection)
  last_ams_update: number;
  // Number of printable objects in current print (for skip objects feature)
  printable_objects_count: number;
  // Whether the active 3MF supports per-object skipping (slicer's
  // gcode_label_objects AND exclude_object both true in project settings).
  // Skip-objects button is gated on this AND printable_objects_count >= 2.
  skip_objects_supported: boolean;
  mqtt_recording?: boolean;
  mqtt_recording_bytes?: number;
  // Fan speeds (0-100 percentage, null if not available for this model)
  cooling_fan_speed: number | null;  // Part cooling fan
  big_fan1_speed: number | null;     // Auxiliary fan
  big_fan2_speed: number | null;     // Chamber/exhaust fan
  heatbreak_fan_speed: number | null; // Hotend heatbreak fan
  // Fans reported through device.airduct (#2576). The second auxiliary fan —
  // a kit on the P2S, factory-fitted on the X2D — has no flat big_fanX_speed
  // field at all, which is why nothing could show it. Present only on printers
  // with an airduct; the list contains only fans that physically exist.
  airduct_fans?: AirductFan[];
  // What each heater will accept, as [min, max]. Server-supplied because the
  // answer depends on the model, on what the printer reported, and on the mains
  // voltage — a table in the browser would be a second source of truth that
  // disagrees the moment any of those changes.
  temperature_limits?: { nozzle?: [number, number]; bed?: [number, number]; chamber?: [number, number] };
  // Per-extruder "a hotend is fitted". ⚠️ A MISSING key means the machine cannot
  // detect this at all (A and P series); only an explicit `false` means no
  // hotend. Treating absent as false would disable the control everywhere.
  ext_has_nozzle?: Record<number, boolean>;
  // Whether the chamber can be COMMANDED, not merely read: the X1C and P2S
  // report a chamber temperature they cannot change.
  supports_chamber_heater?: boolean;
  // Which axes the PRINTER says are homed. ⚠️ This is its own answer, not a
  // browser-session guess — the guess was wrong in both directions: homing from
  // the machine's screen still prompted, and losing home after our command did
  // not. Absent keys mean the printer never reported, which reads as homed.
  axis_at_home?: { x?: boolean; y?: boolean; z?: boolean };
  // Z carries the toolhead (i3 bed-slinger: A1 / A1 Mini / A2L), not the bed.
  // ⚠️ For WORDING only ("Z" / "toolhead" instead of "Bed" / "plate", as
  // BambuStudio labels it) — never flip a jog sign with it; the backend does.
  is_bed_slinger?: boolean;
  // Per-extruder "filament is loaded". Drives whether the extruder graphic shows
  // filament — a picture that always did would be a small lie told often.
  ext_has_filament?: Record<number, boolean>;
  // Whether a timelapse can be recorded, where it would go, and whether that
  // place is nearly full. ⚠️ `reason` is a code, not a sentence — the backend
  // does not know the user's language. Keys: `printModal.timelapseBlocked.*`.
  timelapse_capability?: {
    can_enable?: boolean;
    reason?: string | null;
    /** The default the picker opens on — NOT a reading of the machine. Nothing
     *  on the printer stores a target; BambuStudio defaults its own dialog the
     *  same way and sends the pick with the job. */
    storage?: string;
    /** Both media present, so the operator gets a say. */
    can_choose_storage?: boolean;
    storage_low?: boolean;
    supports_internal?: boolean;
    free_kb?: number | null;
  };
  // Firmware states in which the printer will not accept work. Both arrive on
  // the ordinary LAN push — no cloud account involved — and `consistency_request`
  // is reachable after an SD-card update leaves module versions disagreeing.
  firmware_consistency_request?: boolean;
  firmware_force_upgrade?: boolean;
  // ⚠️ The mode ids this printer OFFERS — never a fixed four. BambuStudio builds
  // one button per entry the printer reported, so a machine that lists two gets
  // two. Empty means no air duct.
  airduct_modes?: number[];
  // "Filter" sub-mode: 1 on, 0 off, -1 absent.
  airduct_sub_mode?: number;
  // Whether the filtration toggle exists at all. It belongs to the cooling mode
  // alone, so both this and airduct_mode decide whether to show it.
  supports_cooling_filter?: boolean;
  firmware_version: string | null;   // Firmware version from MQTT
  // Developer LAN mode: true = enabled, false = disabled, null = unknown
  developer_mode: boolean | null;
  // AMS Filament Backup (auto_switch_filament): true = on, false = off, null = unknown (#1766)
  ams_auto_switch_filament: boolean | null;
  // Firmware-reported ``filam_bak`` groups: extruder id -> global AMS tray ids.
  ams_backup_groups?: Record<string, number[][]> | null;
  // Currently executing macro name (null = no macro running)
  macro_executing: string | null;
  // Queue plate-clear gate (#961): true means the printer is waiting on user
  // confirmation before the next auto-dispatch; false means the gate is released.
  awaiting_plate_clear: boolean;
  // A queue job heating this printer before its start (upstream #3839).
  queue_preheat?: QueuePreheat | null;
  // Whether "Repeat" has a finished queue row to re-arm. The gate can be armed
  // with nothing behind it (a print on a queue-less printer, one already
  // running when BamDude came up, a completion handler still fetching the
  // 3MF), and Repeat then answered 409 to a button the card itself had drawn.
  // Optional: an older backend does not send it, and then the button stays.
  repeat_available?: boolean;
  // BIQU Panda Breath bound to this printer (upstream #1466); null when none is
  // heard or the switch in Settings is off. Sent with the printer offline too.
  panda_breath?: PandaBreathState | null;
  // AMS drying support
  supports_drying: boolean;
  // AMS "Print While Drying" — drying that runs concurrently with an active print
  supports_drying_while_printing: boolean;
  // The AMS can dry, but only from the printer's own screen (P1 series, #2533).
  // Optional: WS payloads from an older backend simply omit it.
  drying_screen_only?: boolean;
}

export interface PrinterCreate {
  name: string;
  serial_number: string;
  ip_address: string;
  access_code: string;
  model?: string;
  location_id?: number | null;
  tag_ids?: number[];
  // Maintenance Mode (#1476). Backend already gates MQTT, queue dispatch,
  // scheduler, metrics and the print picker on this; PATCH /printers/{id}
  // disconnects or reconnects MQTT accordingly.
  is_active?: boolean;
  cleanup_after_print?: boolean;
  mqtt_connection_timeout?: number;
  /** Wear cost per printing hour; null clears it (off). */
  wear_cost_per_hour?: number | null;
  /** Place in the AutoQueue printer order; null clears it (the printer goes last). */
  dispatch_priority?: number | null;
  /** WLED preset mapping (N02); null clears it. */
  wled_config?: WLEDConfig | null;
  secret_actions?: Partial<Record<'external_camera_url' | 'external_camera_snapshot_url', 'keep' | 'clear' | 'replace'>>;
  external_camera_url?: string | null;
  external_camera_type?: string | null;
  external_camera_enabled?: boolean;
  external_camera_snapshot_url?: string | null;  // optional single-frame override (#1177)
  camera_rotation?: number;
  camera_light_auto?: CameraLightPolicy;
  plate_detection_enabled?: boolean;
  plate_detection_roi?: PlateDetectionROI;
  plate_detection_polygon?: PlatePoint[] | null;
  stagger_interval_minutes?: number;
  /** null clears it: the printer weighs what its model does. */
  stagger_load?: number | null;
  swap_mode_enabled?: boolean;
  swap_profile?: string | null;
  require_plate_clear?: boolean;
  /** Create only: whether AutoQueue may place jobs on the printer. Later it is the queue's (`updateQueue`). */
  auto_distribute_eligible?: boolean;
  plate_capacity?: number | null;
  plates_remaining?: number | null;
  plate_changer_show_count?: boolean;
  ams_policies?: { backup_compatibility?: BackupCompatibilityPolicy; auto_stock_spool?: AutoStockSpoolPolicy };
}

// Plate Detection
export interface PlatePoint { x: number; y: number; }

export interface PlateDetectionROI {
  x: number;  // X start % (0.0-1.0)
  y: number;  // Y start % (0.0-1.0)
  w: number;  // Width % (0.0-1.0)
  h: number;  // Height % (0.0-1.0)
}

export interface PlateDetectionResult {
  status?: 'clear' | 'occupied' | 'unavailable';
  is_empty: boolean;
  confidence: number;
  difference_percent: number;
  message: string;
  has_debug_image: boolean;
  debug_image_url?: string;
  needs_calibration: boolean;
  light_warning?: boolean;
  reference_count?: number;
  max_references?: number;
  roi?: PlateDetectionROI;
  polygon?: PlatePoint[] | null;
  source_image_url?: string;
}

export interface PlateDetectionStatus {
  available: boolean;
  calibrated: boolean;
  reference_count: number;
  max_references: number;
  message: string;
}

export interface CalibrationResult {
  success: boolean;
  message: string;
}

export interface PlateReference {
  index: number;
  label: string;
  timestamp: string;
  has_image: boolean;
  thumbnail_url: string;
}

// Archive types
export interface ArchiveDuplicate {
  id: number;
  print_name: string | null;
  created_at: string;
  match_type: 'exact' | 'similar';  // 'exact' = hash match, 'similar' = name match
}

export interface ArchivePart {
  id: number;
  name: string;
  name_key: string;
  quantity: number;
  defective: number;
}

export interface ArchivePartDefect {
  id: number;
  defective: number;
}

/** What came out bad: per part when the print has rows, else one flat count.
 *  Absolute values; the server clamps to each row's (or the print's) quantity. */
export interface DefectsWriteBody {
  parts?: ArchivePartDefect[];
  defective_count?: number;
}

export interface OrderPrintDefects {
  archive_id: number;
  quantity: number;
  defective_count: number;
  parts: ArchivePart[];
  /** Of the parts just called defective, those the order had received or given to free stock already. */
  already_used?: number;
}

export interface WaitingPrint {
  archive_id: number;
  print_name: string | null;
  status: string;
  quantity: number;
  defective_count: number;
  /** Opaque generation of the durable plate-clear gate, when this is a new hold. */
  gate_token: string | null;
  parts: ArchivePart[];
  /** The order a «Repeat» files the new print under — the held row's — and whether it is
   *  open (WS-13 E13 R11). Absent on an older server. */
  repeat_order_code?: string | null;
  repeat_order_open?: boolean | null;
  /** A calibration print's run: «plate clear» only — no defects form, no Repeat, no archive link. */
  calibration?: boolean;
  /** Nobody has recorded this print's result yet. `false` once somebody has – beside the plate,
   *  in Archives, by the bot. Absent on an older server: read as unchecked. */
  outcome_unchecked?: boolean;
}

/** A source a swap declaration is made for. */
export type SwapSourceKind = 'archive' | 'library';

/** A declaration as the wire carries it: never the local user id. */
export interface SwapDeclarationSummary {
  version: number;
  value: boolean;
  sha256: string;
  origin: string;
  declaration_id?: string;
  declared_at?: string;
  actor_label?: string;
  actor_kind?: string;
}

/** What inspect read: the bytes a reprint would print, their current fact and the revision to declare against. */
export interface SwapDeclarationInspect {
  kind: SwapSourceKind;
  id: number;
  sha256: string;
  size_bytes: number;
  display_filename: string;
  current: boolean | null;
  known: boolean;
  revision: string;
  origin: string | null;
  declaration_id: string | null;
}

export interface SwapDeclarationResult {
  kind: SwapSourceKind;
  id: number;
  declaration_id: string;
  value: boolean;
  sha256: string;
  revision: string;
  replayed: boolean;
}

export interface SwapDeclarationHistoryEntry {
  declaration_id: string;
  action: string;
  old_value: boolean | null;
  new_value: boolean | null;
  sha256: string | null;
  actor_label: string;
  actor_kind: string;
  created_at: string | null;
}

export type SwapRefreshJobKind = 'queue' | 'auto_queue';

export interface SwapRefreshCandidate {
  kind: SwapRefreshJobKind;
  id: number;
  revision: string;
  status: string;
  eligible: boolean;
  /** Why this job cannot take the declaration -- a code of the closed list, labelled by the dialog. */
  reason: string | null;
}

export interface SwapRefreshListing {
  kind: SwapSourceKind;
  id: number;
  declaration_id: string;
  value: boolean;
  sha256: string;
  source_revision: string;
  jobs: SwapRefreshCandidate[];
  counts: { eligible: number; refused: number };
}

export interface SwapRefreshResult {
  operation_id: string;
  declaration_id: string;
  value: boolean;
  refreshed: { kind: SwapRefreshJobKind; id: number }[];
  replayed: boolean;
}

function swapSourcePath(kind: SwapSourceKind, id: number): string {
  return kind === 'archive' ? `/archives/${id}` : `/library/files/${id}`;
}

/** What one print wore of one accessory or part, as recorded at its end (spec equipment-wear §5). */
export interface ArchiveWearRow {
  instance_id: number | null;
  subject_code: string;
  subject_name: string;
  subject_serial: string | null;
  basis: WearBasis;
  /** Units in `basis`: hours, prints or grams. */
  units: number;
  /** Null = no valuation, never a zero. */
  amount: number | null;
  rate: number | null;
  /** Came back with a Git restore: history, read by no counter. */
  restored: boolean;
}

export interface Archive {
  /** Workshop accounting projection; archive names, paths and file links are withheld. */
  restricted?: boolean;
  end_time_source?: 'slicer_estimate' | null;
  id: number;
  printer_id: number | null;
  project_id: number | null;
  /** Pass 2: which line of the order this print counts against. NULL means the
   *  print is bound to the order but to no line — the order's "other prints". */
  project_line_id: number | null;
  project_name: string | null;
  /** The order's status — a reprint inherits it only while it is open (WS-13 E13 ARC-08). */
  project_status?: string | null;
  /** The order's colour for the archive's label (WS-13 E13 ARC-01). */
  project_color?: string | null;
  /** The library file this print was dispatched from (m014). NULL for an
   *  external print or one whose source was never matched into the library —
   *  a print card can only link to `/archives?file=<id>` when it is set. */
  library_file_id: number | null;
  filename: string;
  file_path: string;
  file_size: number;
  content_hash: string | null;
  // Hash of the UNPATCHED source (library file or prior archive) when known.
  // NULL for external prints. Dedup groups by `effective_hash`.
  source_content_hash: string | null;
  // Patch identifiers applied before upload (v1: informational).
  /** Patches applied before upload: identifiers and descriptor objects, as the dispatch wrote them. */
  applied_patches: Array<string | Record<string, unknown>> | null;
  /** The preheat's max wait ran out before its targets and the print went anyway (upstream #3839). */
  preheat_note?: PreheatNote | null;
  // Group key for duplicate detection: source_content_hash ?? content_hash.
  effective_hash: string | null;
  thumbnail_path: string | null;
  timelapse_path: string | null;
  source_3mf_path: string | null;
  f3d_path: string | null;
  duplicates: ArchiveDuplicate[] | null;
  duplicate_count: number;
  duplicate_sequence: number;  // 0 = original, 1+ = nth duplicate
  original_archive_id: number | null;  // ID of the first/original archive
  object_count: number | null;
  // gcode_label_objects AND exclude_object. Badge in the list; the preview
  // modal explains what it means rather than hiding itself when false.
  skip_objects_supported: boolean;
  mqtt_recording?: boolean;
  mqtt_recording_bytes?: number;
  print_name: string | null;
  print_time_seconds: number | null;
  actual_time_seconds: number | null;  // Computed from started_at/completed_at
  time_accuracy: number | null;  // Percentage: 100 = perfect, >100 = faster than estimated
  filament_used_grams: number | null;
  filament_type: string | null;
  filament_color: string | null;
  layer_height: number | null;
  total_layers: number | null;
  nozzle_diameter: number | null;
  bed_temperature: number | null;
  bed_type: string | null;  // Build plate type from 3MF (e.g. "Cool Plate", "Textured PEI Plate")
  nozzle_temperature: number | null;
  sliced_for_model: string | null;  // Printer model this file was sliced for
  // Which plate of the source 3MF was actually printed (m038). NULL for
  // archives where the index couldn't be inferred (some legacy / external
  // prints) — frontend falls back to "first plate" behaviour.
  plate_index: number | null;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  extra_data: Record<string, unknown> | null;
  makerworld_url: string | null;
  designer: string | null;
  external_url: string | null;
  is_favorite: boolean;
  tags: string | null;
  notes: string | null;
  cost: number | null;
  /** The print still runs: `cost` is the start placeholder at the default
   *  filament price, replaced from the spools when the print ends. */
  cost_is_estimate?: boolean;
  /** A print that did not finish and whose filament was never measured: `cost` is the whole
   *  plate's figure, not what this run used. Sent by the list and the detail reads only. */
  cost_is_full_print?: boolean;
  /** Only in the answer to an edit: the status changed, but free stock could not follow on
   *  some part (already used) — the shelf needs a correction by hand. */
  stock_not_followed?: boolean;
  /** Only in the answer to an edit: of the parts just called defective, those the print's order had
   *  received or given to free stock already — they are written off there by hand. */
  defects_already_used?: number;
  photos: string[] | null;
  failure_reason: string | null;
  quantity: number;
  /** Scrap out of this plate. Raised automatically when objects are skipped
   *  (the printer's own s_obj list, so screen-initiated skips count too) and
   *  editable by hand. Never subtracted from quantity or any total. */
  defective_count: number;
  /** When somebody looked at this print's result — a defects write (a zero too) or the explicit
   *  «No defects» mark. Not a verdict: fitness is `defective_count`. Older servers omit both. */
  outcome_checked_at?: string | null;
  /** The server's answer to «is this completed print still waiting for that look». */
  outcome_unchecked?: boolean;
  energy_kwh: number | null;
  energy_cost: number | null;
  /** Wear charged to this run and the rate per printing hour that was applied; null = no figure
   *  (no rate on the printer, or a start or end nobody measured), never a zero. Older servers omit both. */
  wear_cost?: number | null;
  wear_rate?: number | null;
  /** The printer's counter hours the figure was charged for, and how much of it (over how many of those
   *  hours) is depreciation; the rest is at `wear_rate`. Null on a print stamped before the counter was kept. */
  wear_hours?: number | null;
  wear_depreciation?: number | null;
  wear_depreciation_hours?: number | null;
  /** The printer's part of `wear_cost`; the rest is the accessories' and parts' rows. Null = no figure. */
  wear_printer_cost?: number | null;
  /** The print's measured end was recorded (a figure may still be null: nothing was charged). */
  wear_stamped?: boolean;
  /** What the print wore of each accessory and part — only the archive's own page carries them. */
  wear_rows?: ArchiveWearRow[];
  /** How many such rows it has — every view carries it. */
  wear_rows_count?: number;
  /** What `energy_kwh` is — never read off the number alone (spec plug-meter-watchdog W11):
   *  `estimated` from the power history over a stalled counter, `unavailable` with no usable
   *  figure (not a zero), `approximate` a counter difference over a recovered window, `measured`
   *  the counter's difference; null when there is no energy at all. Older servers omit it. */
  energy_status?: 'measured' | 'approximate' | 'estimated' | 'unavailable' | null;
  /** Share of an estimated window the power history covered, 0..1. */
  energy_coverage?: number | null;
  /** `meter_stalled` for an estimate; why, for an unavailable figure. */
  energy_reason?: string | null;
  /** The one figure the archive shows: filament + energy + wear, the parts that are known — the
   *  server's sum, which its «cost» sort orders by too; null when no part is, never a zero. */
  total_cost?: number | null;
  /** The total is not exact yet («≈»): the print runs, its filament is the whole plate's, or its
   *  energy is estimated, approximate or unknown. */
  total_cost_is_estimate?: boolean;
  swap_compatible: boolean;
  /** Is `swap_compatible` a declaration, or the unknown's False? Decode both with `decodeSwapFact`. */
  swap_compatibility_known: boolean;
  /**
   * The SOURCE pair a future reprint reads -- an operator's declaration first -- apart from the executed run's
   * pair above. Decode it with `decodeSourceSwapFact`; never mix the two.
   */
  source_swap_compatible?: boolean;
  source_swap_compatibility_known?: boolean;
  source_swap_declaration?: SwapDeclarationSummary | null;
  // Queue attribution (m019). Queue-driven archives carry the originating
  // queue_id + batch_id; external / direct-dispatch archives get queue_id
  // (the printer's default queue) but no batch_id.
  queue_id: number | null;
  batch_id: string | null;
  // Verbose diagnostic for failures — the "hover to see why" twin of
  // ``failure_reason`` (short cause code).
  error_message: string | null;
  created_at: string;
  // User tracking (Issue #206)
  created_by_id: number | null;
  created_by_username: string | null;
  // Parts (parts ledger items associated with this archive)
  parts?: ArchivePart[];
}

/**
 * GET /statistics/aggregate — everything the Stats page and the archive calendar
 * fold, folded on the server.
 *
 * Sized by the date range rather than by the number of prints. It replaces
 * `GET /archives/slim`, which returned at most 10 000 rows newest-first with no
 * total and no flag, so on a busy farm "all time" quietly meant "the last few
 * weeks" and the calendar quietly lost the start of its own month.
 *
 * Bucket keys are already local to this browser's zone (sent as
 * `X-Client-Timezone`), so they are read as-is — never re-parsed as UTC.
 */
export interface BucketMetrics {
  prints: number;
  completed: number;
  failed: number;
  grams: number;
  cost: number;
  energy_cost: number;
  quantity: number;
  seconds: number;
}

export interface AggregateBucket {
  /** `2026-09-08` when granularity is `day`, `2026-09-08T14` when `hour`. */
  at: string;
  /** Keyed on created_at: the activity calendar, heat-map and weekday habits. */
  started: BucketMetrics;
  /** Keyed on completed_at ?? created_at: the archive calendar and trends. */
  ended: BucketMetrics;
}

export interface AggregateHourCell { hour: number; prints: number; failures: number }
export interface AggregatePrinterRow {
  printer_id: number | null;
  prints: number;
  grams: number;
  seconds: number;
  completed: number;
  failed: number;
}
export interface AggregateMaterialRow {
  material: string;
  prints: number;
  grams: number;
  seconds: number;
  completed: number;
  failed: number;
}
export interface AggregateColorRow { color: string; prints: number; grams: number }
/** Filament drawn from the spools sharing one material number, and its cost. */
export interface AggregateMaterialNumberRow { material_number: string; grams: number; cost: number; spools: number }
export interface AggregateDurationRow { bucket: string; prints: number }
export interface AggregateTotals {
  prints: number;
  completed: number;
  failed: number;
  grams: number;
  cost: number;
  energy_kwh: number;
  energy_cost: number;
  quantity: number;
  seconds: number;
  printers: number;
  /** Prints whose energy is estimated (inside `energy_kwh`) / has no usable figure (outside it). */
  energy_estimated?: number;
  energy_unavailable?: number;
}
export interface AggregateRecords {
  longest: { archive_id: number; print_name: string | null; seconds: number } | null;
  heaviest: { archive_id: number; print_name: string | null; grams: number } | null;
  costliest: {
    archive_id: number;
    print_name: string | null;
    total: number;
    cost: number;
    energy_cost: number;
    /** Wear inside `total`; older servers omit it. */
    wear_cost?: number;
  } | null;
  success_streak: number;
}

export interface ArchiveAggregate {
  timezone: string;
  granularity: 'day' | 'hour';
  buckets: AggregateBucket[];
  by_hour_of_day: AggregateHourCell[];
  by_printer: AggregatePrinterRow[];
  by_material: AggregateMaterialRow[];
  by_color: AggregateColorRow[];
  by_material_number?: AggregateMaterialNumberRow[];
  by_duration: AggregateDurationRow[];
  totals: AggregateTotals;
  records: AggregateRecords;
}

export interface PaginationMeta {
  total: number;
  current_page: number;
  per_page: number;
  last_page: number;
}

export interface PaginatedArchiveResponse {
  data: Archive[];
  meta: PaginationMeta;
}

export interface ArchiveFilterOptions {
  materials: string[];
  colors: string[];
  tags: string[];
}

export interface ArchiveListParams {
  page?: number;
  per_page?: number;
  all?: boolean;
  printer_id?: number;
  project_id?: number;
  library_file_id?: number;
  date_from?: string;
  date_to?: string;
  search?: string;
  collection?: string;
  material?: string;
  colors?: string;
  color_mode?: string;
  favorites_only?: boolean;
  hide_failed?: boolean;
  hide_duplicates?: boolean;
  tag?: string;
  /** 'unchecked' — completed prints whose result nobody has checked yet. */
  outcome?: 'unchecked';
  sort_by?: string;
}


export interface DefectsByPrinter {
  printed: number;
  defective: number;
}

export interface ArchiveStats {
  total_prints: number;
  successful_prints: number;
  failed_prints: number;
  cancelled_prints: number;
  /** «Dispatch errors»: failed attempts to START a print. In Total Prints, never in the
   *  Success Rate. Optional — an older backend says nothing. */
  dispatch_failed_prints?: number;
  total_print_time_hours: number;
  total_filament_grams: number;
  total_cost: number;
  prints_by_filament_type: Record<string, number>;
  prints_by_printer: Record<string, number>;
  average_time_accuracy: number | null;
  time_accuracy_by_printer: Record<string, number> | null;
  /** Completed prints in the period: what came off each printer's plates and
   *  how much went in the bin. Optional — an older backend says nothing. */
  defects_by_printer?: Record<string, DefectsByPrinter>;
  /** Wear charged to the prints in the period (the figures stamped on them, summed). Older servers omit it. */
  total_wear_cost?: number;
  // Two pairs, deliberately. `print_*` is measured between the start and end of
  // each print and honours the date filter; `total_*` is what the plugs
  // themselves counted, idle included, and all-time comes from their lifetime
  // counters. The gap between them is what standing still costs.
  print_energy_kwh: number;
  print_energy_cost: number;
  /** Of the prints in `print_*`: estimated from the power history (inside the sums), and with no
   *  usable figure (outside them, never a zero). `total_*` never holds an estimate. */
  print_energy_estimated?: number;
  print_energy_unavailable?: number;
  total_energy_kwh: number;
  total_energy_cost: number;
  // True when a date-filtered total-consumption query is running on incomplete
  // snapshot history (e.g. right after upgrade, before hourly snapshots have
  // a baseline). UI should explain why the number may undercount.
  energy_data_warming_up?: boolean;
}

export interface TagInfo {
  name: string;
  count: number;
}

export interface FailureAnalysis {
  period_days: number;
  total_prints: number;
  failed_prints: number;
  /** Dispatch errors in the period, outside the failure rate (optional on older backends). */
  dispatch_failed_prints?: number;
  failure_rate: number;
  failures_by_reason: Record<string, number>;
  failures_by_filament: Record<string, number>;
  failures_by_printer: Record<string, number>;
  failures_by_hour: Record<number, number>;
  recent_failures: Array<{
    id: number;
    print_name: string;
    failure_reason: string | null;
    filament_type: string | null;
    printer_id: number | null;
    created_at: string | null;
  }>;
  trend: Array<{
    week_start: string;
    total_prints: number;
    failed_prints: number;
    failure_rate: number;
  }>;
}

// Archive Comparison types
export interface ComparisonArchiveInfo {
  id: number;
  print_name: string;
  status: string;
  created_at: string | null;
  printer_id: number | null;
  project_name: string | null;
}

export interface ComparisonField {
  field: string;
  label: string;
  unit: string | null;
  values: (string | number | null)[];
  raw_values: (string | number | null)[];
  has_difference: boolean;
}

export interface SuccessCorrelationInsight {
  field: string;
  label: string;
  insight: string;
  success_avg?: number;
  failed_avg?: number;
  success_values?: string[];
  failed_values?: string[];
}

export interface SuccessCorrelation {
  has_both_outcomes: boolean;
  message?: string;
  successful_count?: number;
  failed_count?: number;
  insights?: SuccessCorrelationInsight[];
}

export interface ArchiveComparison {
  archives: ComparisonArchiveInfo[];
  comparison: ComparisonField[];
  differences: ComparisonField[];
  success_correlation: SuccessCorrelation;
}

export interface SimilarArchive {
  archive: {
    id: number;
    print_name: string;
    status: string;
    created_at: string | null;
  };
  match_reason: string;
  match_score: number;
}

export interface ProjectAttachment {
  filename: string;
  original_name: string;
  size: number;
  uploaded_at: string;
}

/** Built-in inventory bulk delete/archive/restore result (#1795). */
export interface BulkActionResult {
  deleted?: number;
  archived?: number;
  already_archived?: number;
  restored?: number;
  already_active?: number;
  /** Ids that no longer exist — reported, never fatal to the batch. */
  not_found: number[];
  /** Spools a bulk delete left alone because they have usage history or are in use: archive those instead. */
  refused?: number[];
}

/**
 * Spoolman bulk result. Spoolman is remote, so rows fail individually: a
 * populated `errors` with `updated/deleted/... === 0` is all-failed, and a mix
 * is partial. The UI branches on that instead of reporting a green "0 done".
 */
export interface SpoolmanBulkResult {
  updated?: number;
  deleted?: number;
  archived?: number;
  restored?: number;
  /** A refusal carries its code and, for `spool_in_use`, its reasons (C047 §C7). Never a confirmed delete. */
  errors: { id: number; status: number; detail: string; code?: string; reasons?: string[] }[];
  /** Bulk delete only: confirmed deletes whose local cleanup left something to say (C047 §C7). */
  warnings?: SpoolmanDeleteWarning[];
}

/** What a confirmed Spoolman delete's local cleanup says (C047 §C5, §C7). */
export interface SpoolmanDeleteWarning {
  id?: number;
  code: 'local_cleanup_failed' | 'local_cleanup_skipped' | 'slot_kept_feeding';
  slots?: { printer_id: number; ams_id: number; tray_id: number }[];
}

export interface SpoolmanDeleteResult {
  status: 'deleted';
  warning?: SpoolmanDeleteWarning;
}

/**
 * A bulk "Reset counter" answer. Spoolman lists the spools it refused in
 * `errors`; the built-in route names ids that matched nothing in `not_found`.
 */
export interface BulkResetResult {
  reset: number;
  errors?: { id: number; status: number; detail: string }[];
  not_found?: number[];
}

// Timeline Types
export interface TimelineEvent {
  event_type: string;
  timestamp: string;
  title: string;
  description: string | null;
  metadata: Record<string, unknown> | null;
}

// ---------------------------------------------------------------------------
// Orders / products / customers (projects redesign, pass 2)
//
// These mirror the pass-1 wire schemas one field per field — see
// `backend/app/schemas/{customer,product,project}.py`. They replaced the
// legacy `Project*` / BOM / print-plan / template types, which went out with
// the pages that read them.
//
// "Order" is the UI's name for what the backend still calls a project — the
// endpoint paths stay `/projects/*`, so a function name and a URL deliberately
// disagree here. The wire is the thing that cannot be renamed cheaply.
// ---------------------------------------------------------------------------

/** `active` is the only OPEN status. The other two are closed ledgers. */
export type ProjectStatus = 'active' | 'completed' | 'cancelled';
/** An active order's stage — set by hand only (spec workshop-order-stage, rule 4). */
export type OrderStage = 'prep' | 'printing' | 'qc';
/** What the wire says: the column while active, `done` once completed (rule 2). */
export type OrderStageShown = OrderStage | 'done';
export const ORDER_STAGES: readonly OrderStage[] = ['prep', 'printing', 'qc'];
/** Someone who may be made responsible for an order — an active user. */
export interface OrderAssignee {
  id: number;
  username: string;
}
export type ProjectPriority = 'low' | 'normal' | 'high' | 'urgent';

/**
 * One part of a product, counted against one order line. `need` is what the
 * line asks for, `usable` what has been printed and is not scrap, `surplus`
 * what was printed beyond the need — all server-computed, never derived here.
 */
export interface PartFigures {
  extra_qty?: number;
  extra_percent?: number;
  extra_received_qty?: number;
  part_id: number;
  name: string;
  qty_per_unit: number;
  need: number;
  usable: number;
  count_adjustment?: number;
  in_progress: number;
  remaining: number;
  surplus: number;
  /** Bound to a variant option — whichever option the line chose (WS-13 E4 H02). */
  variant: boolean;
  /** This line's parts already waiting in a queue — the map the plan subtracts
   *  (WS-13 E4 H04). */
  queued: number;
  /** The part of `surplus` still to move — the number «bank surplus» moves (WS-13 E6 H01). */
  bankable: number;
  /** Individual parts still allocated to this order, distinct from free stock. */
  allocated_qty?: number;
  /** Allocated loose parts already used in mixed receipts. */
  stock_used_qty?: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** A purchased part of one line (WS-13 E4 H03). `need` = per × the line's stored
 *  quantity; how much was bought is the order's `procurement`, not the line's. */
export interface LinePurchasedPart {
  part_id: number;
  name: string;
  per: number;
  need: number;
  variant: boolean;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** `product` — kits of the product; `parts` — a set of its parts, quantity 1 for
 *  good (spec workshop-product-variants, rules 15–17). */
export type LineMode = 'product' | 'parts';

export interface LineChoice {
  group_id: number;
  group_name: string;
  option_id: number;
  option_name: string;
  is_default: boolean;
}

export interface LineChangedPart {
  part_id: number;
  name: string;
  qty: number;
  /** What the chosen configuration gives without the change; for a parts line,
   *  the product's own count per unit. */
  standard_qty: number;
}

export interface LineSavedPart {
  part_id: number;
  identity: string;
  name: string;
  kind: ProductPartKind;
  qty: number;
  in_catalog: boolean;
  manual: boolean;
}

/** The saved choice, overrides and editable document rows. */
export interface LineConfiguration {
  choices: LineChoice[];
  changed_parts: LineChangedPart[];
  saved_parts?: LineSavedPart[];
  count_identities?: Record<number, string>;
  revision?: number | null;
  origin?: 'order' | 'migration' | null;
}

/** `PUT …/configuration`: `choices` `{group_id: option_id}`, `part_counts`
 *  `{part_id: qty}` — the whole set of changed (or, for a parts line, wanted) counts. */
export interface LineConfigurationBody {
  choices: Record<number, number>;
  part_counts: Record<number, number>;
  expected_revision?: number;
  part_edits?: Record<number, number>;
  saved_part_edits?: Record<string, number>;
  catalog_part_edits?: Record<string, number>;
  review_version?: string;
}

export interface LinePartCandidates {
  revision: number;
  catalog_version: string;
  quantity: number;
  variant_available: boolean;
  variant_names: string[];
  parts: {
    id: number;
    part_identity: string;
    name: string;
    kind: string;
    compatible: boolean;
    saved_qty: number;
    suggested_qty: number;
    extra_percent: number;
  }[];
}

export interface LinePartAdd {
  part_id: number;
  part_identity: string;
  quantity: number;
  all_parts: boolean;
  expected_revision: number;
  expected_quantity: number;
  catalog_version: string;
  reservation_review: Pick<LineConfigurationImpact, 'reserved_before' | 'reserved_after' | 'finished_before' | 'finished_after' | 'part_reservation_version'>;
  command_id: string;
}

export interface DroppedPart {
  part_id: number;
  name: string;
  per_before: number;
  per_after: number;
  /** Already printed under this line / waiting in a queue for it. */
  printed: number;
  queued: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** What a configuration change would do — the server's dry run (rule 14). */
export interface LineConfigurationImpact {
  changes?: DroppedPart[];
  review_version?: string | null;
  reserved_before: number;
  reserved_after: number | null;
  /** Ready units the line holds and would hold in the new configuration's position. */
  finished_before: number;
  finished_after: number | null;
  part_reservation_version?: string | null;
  released_parts?: { part_id: number; name: string; quantity: number }[];
  dropping: DroppedPart[];
}

export interface ProjectLine {
  /** The line's product's mark: a new file version changed its parts or left a plate unpaired. */
  version_notice?: VersionNotice | null;
  /** The sum of the product's files' waiting jobs still on a previous version. */
  version_lag?: VersionLag | null;
  id: number;
  product_id: number;
  product_name: string;
  /** WS-13 E4 H01 — a line whose product is gone reads as none of them. */
  product_sku: string | null;
  product_origin: ProductOrigin;
  /** The EFFECTIVE cover — the column, else the first picture. */
  product_has_cover: boolean;
  quantity: number;
  material: string | null;
  color: string | null;
  note: string | null;
  sort_order: number;
  units_printed: number;
  /** Kits taken off the product's free stock instead of being printed (pass 8,
   *  Decision 4). Read back from the LEDGER, so it is what was actually
   *  reserved — the server clamps the request to `min(asked, quantity,
   *  kits_available)` — and not what the dialog asked for. `units_printed`
   *  stays prints only; "done" is the two added, which is what `progress` is. */
  from_stock_units: number;
  /** The split of `from_stock_units`: ready units off the finished-goods shelf
   *  and kits off the free-parts one (spec workshop-add-to-order, rule 14). */
  from_finished: number;
  from_kit_units: number;
  /** The line's stock counters (spec workshop-order-issue, rule 23): assembled from its
   *  kits, received from its prints, issued to the customer, and on the shelf under the
   *  order now. A parts line sums its parts. Anything but zero in the first three means
   *  the line's stock has MOVED: its stock numbers are only added to from then on. */
  assembled: number;
  received: number;
  issued: number;
  held: number;
  /** Written off under the order — made again (spec workshop-order-issue-followups, rule 44).
   *  Anything but zero means the stock has moved, too. */
  written_off: number;
  /** Printed-and-stock coverage, capped at this line's quantity. */
  covered_units: number;
  progress: number;
  parts: PartFigures[];
  purchased: LinePurchasedPart[];
  /** Archives attributed to this line, in processing order. One archive can
   *  appear under two lines — this is not a partition of the order's prints. */
  archive_ids: number[];
  prints_in_progress: number;
  prints_queued: number;
  mode: LineMode;
  /** Stable identity of the configuration (the finished-goods key of WS-09). */
  config_key: string;
  configuration: LineConfiguration;
}

export interface ProjectLineCreate {
  product_id: number;
  quantity?: number;
  material?: string | null;
  color?: string | null;
  note?: string | null;
  /** Kits to reserve off the product's free stock. Omitted means zero, and the
   *  dialog omits it rather than sending a 0 nobody typed. */
  from_stock_units?: number;
  /** Ready units off the finished-goods shelf; omitted means zero. */
  from_finished?: number;
  /** Omitted means `product`. A parts line has quantity 1 and no stock. */
  mode?: LineMode;
  /** `{group_id: option_id}`; a group left out takes its standard option. */
  choices?: Record<number, number>;
  part_counts?: Record<number, number>;
}

export interface ProjectLineUpdate {
  plate_fit?: PlateFitConfirmation;
  quantity?: number;
  material?: string | null;
  color?: string | null;
  note?: string | null;
  sort_order?: number;
  /** ⚠️ Absent (or null) leaves the reservation ALONE; a number REWRITES it —
   *  release + reserve in one server transaction. Unlike `quantity`, this field
   *  has a meaningful "don't touch it", which is why the line editor sends it
   *  only when the operator moved the box. */
  from_stock_units?: number | null;
  /** Ready units — absent leaves them alone, a number rewrites them; only an
   *  ACTIVE order takes them (409 otherwise). */
  from_finished?: number | null;
}

export interface PlateFitConfirmation {
  basis: string; plate_ids: number[]; runs: { plate_id: number; count: number }[];
  acknowledge_large_change: boolean;
  replace_pending?: boolean; acknowledge_queue_change?: boolean;
}
export interface PlateFitOption {
  quantity: number;
  from_finished?: number; from_kits?: number; stock_parts?: Record<string, number>;
  runs: { plate_id: number; count: number }[];
  parts: { part_id: number; name: string; required: number; allocated: number; completed: number; printing: number; queued: number; new_printed: number; other_coverage?: number; free_stock?: number }[];
  print_time_seconds: number | null; filament_used_grams: number | null;
}
export interface PlateFitResponse {
  line_id: number; current_quantity: number; around: number; basis: string; plate_ids: number[];
  plates: { plate_id: number; library_file_id: number; plate_index: number; filename: string | null; hidden: boolean;
    printer_model: string | null; print_time_seconds: number | null; filament_used_grams: number | null }[];
  options: PlateFitOption[];
  lower: 'found' | 'none' | 'limited'; upper: 'found' | 'none' | 'limited'; current: 'found' | 'none' | 'limited';
  quantity_limit: number;
  removable_auto_ids: number[];
}

/** A purchased part rolled up across every line of the order. */
export interface ProcurementRow {
  part_id: number;
  part_identity?: string | null;
  name: string;
  need: number;
  acquired: number;
  remaining: number;
  /** WS-13 E1 PR1–PR3 — the part's price and link, and the two costs off them. */
  unit_price: number | null;
  sourcing_url: string | null;
  /** need × price; null without a price (0 with a zero price). */
  planned_cost: number | null;
  /** min(acquired, need) × price; 0 when nothing was bought, null when bought at an unknown price. */
  acquired_cost: number | null;
  /** The part's picture (spec procurement-stock-images R1); absent from an older server. */
  image?: PartImageRef | null;
}

export interface ProjectFigures {
  dispatch?: {
    ordered: number;
    issued: number;
    held: number;
    available: number;
    outstanding: number;
    shortfall: number;
  } | null;
  ordered: number;
  printed: number;
  /** Sum of each line's capped printed-and-stock coverage. */
  covered_units: number;
  complete: number;
  remaining: number;
  total_time_seconds: number;
  total_filament_grams: number;
  /** Actual filament portion of `total_cost`; older servers omit it. */
  total_filament_cost?: number;
  /** Actual electricity portion of `total_cost`; older servers omit it. */
  total_energy_cost?: number;
  /** Prints whose energy is estimated (inside `total_energy_cost`) / has no usable figure. */
  energy_estimated?: number;
  energy_unavailable?: number;
  /** Wear portion of `total_cost` (printing hours × each printer's rate); older servers omit it. */
  total_wear_cost?: number;
  total_cost: number;
  defective: number;
  /** null when the order carries no price — not zero, which would read as
   *  "sold at cost". */
  margin: number | null;
  progress: number;
  other_prints_count: number;
  all_printed: boolean;
  /** Σ over the lines of what was taken off free stock (pass 8). `ordered` and
   *  `printed` stay literal — the customer ordered that many, the farm printed
   *  this many — and this is the third number beside them. */
  from_stock_units: number;
  /** What «Списати надлишок» would still move, in PARTS (Ruling 30): Σ over the
   *  lines and their parts of `surplus − already_banked`. The bank button is
   *  enabled on exactly this and on nothing it computes itself — it gated on
   *  the surplus before, which banking never lowers, so it stayed lit for ever
   *  over an order that answered "nothing to bank". */
  bankable_surplus: number;
  prints_in_progress: number;
  prints_queued: number;
  /** WS-13 E1 OR8 — the lines' «issued» / «held» counters, summed by the server. */
  issued_units: number;
  held_units: number;
  /** WS-13 E1 PR4–PR7 — the purchases beside the prints' `total_cost` / `margin`,
   *  which keep their meaning. null = one bought part has no price; the known part
   *  and `procurement_partial` say how much is known. */
  procurement_cost: number | null;
  procurement_known_cost: number;
  procurement_partial: boolean;
  cost_with_procurement: number | null;
  margin_with_procurement: number | null;
}

/** WS-13 E1 CN1 — the order page's tab badges. */
export interface OrderCounts {
  /** The «Prints» tab's rows: the order's prints outside the trash, whatever their status. */
  prints: number;
  /** The order's dispatch notes. */
  issues: number;
}

/** Who receives the order — a contact of its customer. */
export interface OrderContact {
  id: number;
  code: string;
  name: string | null;
  role: string | null;
  phone: string | null;
  email: string | null;
}

export interface AutoEjectSettings {
  difference_threshold: number;
  skip_check: boolean;
}

export interface Order {
  auto_eject_settings?: AutoEjectSettings;
  auto_eject_enabled?: boolean;
  id: number;
  code: string;
  name: string;
  customer_id: number | null;
  customer_name: string | null;
  contact_id: number | null;
  contact: OrderContact | null;
  description: string | null;
  color: string | null;
  status: ProjectStatus;
  /** `null` for a cancelled order, which has no stage. */
  stage: OrderStageShown | null;
  responsible_id: number | null;
  responsible_name: string | null;
  notes: string | null;
  attachments: ProjectAttachment[] | null;
  tags: string | null;
  due_date: string | null;
  priority: ProjectPriority;
  price: number | null;
  url: string | null;
  /** The order's number in another system (m285); always sent — optional only for older fixtures. */
  external_id?: string | null;
  /** The DrukArmy request it was made of; always sent — optional only for older fixtures. */
  drukarmy_request_id?: number | null;
  cover_image_filename: string | null;
  created_at: string;
  updated_at: string;
  lines: ProjectLine[];
  procurement: ProcurementRow[];
  figures: ProjectFigures;
  counts: OrderCounts;
  /** Prints bound to the order that no line could take. */
  other_archive_ids: number[];
}

export interface OrderListItem {
  id: number;
  code: string;
  /** Shown beside `code` through `orderCodeLabel`; always sent — optional only for older fixtures. */
  external_id?: string | null;
  /** The DrukArmy request it was made of; always sent — optional only for older fixtures. */
  drukarmy_request_id?: number | null;
  name: string;
  customer_id: number | null;
  customer_name: string | null;
  color: string | null;
  status: ProjectStatus;
  /** `null` for a cancelled order, which has no stage. */
  stage: OrderStageShown | null;
  responsible_id: number | null;
  responsible_name: string | null;
  due_date: string | null;
  priority: ProjectPriority;
  price: number | null;
  tags: string | null;
  cover_image_filename: string | null;
  created_at: string;
  lines_count: number;
  ordered: number;
  printed: number;
  covered_units: number;
  remaining: number;
  progress: number;
  /**
   * Kits taken off free stock across the order (pass 8, Decision 5) — shown on
   * the card beside `printed` when it is greater than zero.
   *
   * The order's own sum, CAPPED per line by the server (`project_figures`), so
   * it is the same number the order page's figures tile shows. `printed` and
   * `ordered` beside it stay literal: one is prints, the other is the shelf.
   */
  from_stock_units: number;
  /** Units (a parts line: parts) issued to the customer — «issued X of Y» beside `ordered`. */
  issued_units: number;
  /** One entry per line, in line order. The id is what the card's cover URL is
   *  built from, so a line whose product HAS a cover shows it and one that has
   *  none keeps its place as a placeholder. */
  line_products: LineProduct[];
  /** WS-13 E1 OR2 — the lines' distinct materials, in line order («any» adds nothing). */
  materials: string[];
  /** WS-13 E1 OR3 — the distinct products, in line order, the whole list (a card
   *  draws the first three and «+N» off its length). */
  products: LineProduct[];
  /** WS-13 E9 A02 — the order's lines of the product the list is filtered by
   *  (`product_id`), in line order; `null` when the list is not filtered by one. */
  product_lines?: ProductLineRef[] | null;
  prints_in_progress: number;
  prints_queued: number;
  /** WS-13 E6 H02 — the order's bankable surplus; the list menu offers «surplus to stock» only above 0. */
  bankable_surplus: number;
}

/** An order line's product, reduced to what a card strip needs. */
export interface LineProduct {
  product_id: number;
  has_cover: boolean;
}

export interface OrderCreate {
  auto_eject_settings?: AutoEjectSettings;
  auto_eject_skip_acknowledged?: boolean;
  auto_eject_enabled?: boolean;
  name: string;
  customer_id?: number | null;
  contact_id?: number | null;
  description?: string | null;
  color?: string | null;
  notes?: string | null;
  tags?: string | null;
  due_date?: string | null;
  priority?: ProjectPriority;
  price?: number | null;
  url?: string | null;
  external_id?: string | null;
  /** Absent → the server makes the author responsible; null → nobody. */
  responsible_id?: number | null;
}

export interface OrderUpdate {
  auto_eject_settings?: AutoEjectSettings;
  auto_eject_skip_acknowledged?: boolean;
  auto_eject_enabled?: boolean;
  name?: string;
  description?: string | null;
  color?: string | null;
  status?: ProjectStatus;
  notes?: string | null;
  tags?: string | null;
  url?: string | null;
  /** Null clears it, as for `url`. */
  external_id?: string | null;
  customer_id?: number | null;
  contact_id?: number | null;
  due_date?: string | null;
  priority?: ProjectPriority;
  price?: number | null;
  responsible_id?: number | null;
  /** Only beside `status: 'cancelled'`: what the order printed and did not receive goes to the
   *  free stock with the cancel. Needs `stock:move`. */
  prints_to_stock?: boolean;
}

/** What a cancel could give to the free stock (`GET /projects/{id}/cancel-preview`). */
export interface CancelPreview {
  parts: { name: string; count: number }[];
  /** Prints no line counts: their good parts stay with the order until the print is taken out of it. */
  uncounted_prints: number;
  /** The reader has `stock:move`. */
  can_move: boolean;
}

/** The filters compose server-side; `product_id` selects orders that have a
 *  line of that product, `stage` = `done` selects completed orders. */
export interface OrderListParams {
  status?: ProjectStatus;
  customer_id?: number;
  product_id?: number;
  stage?: OrderStageShown;
  responsible_id?: number;
}

/**
 * The paged mode of the projects section's three lists (spec
 * projects-lists-parity). Sending `page` is the switch: without it each
 * endpoint answers the flat array its many other readers take.
 */
export interface PagedListParams {
  page?: number;
  per_page?: number;
  all?: boolean;
  q?: string;
  sort_by?: string;
}
export interface OrderListTotals {
  active: number;
  completed: number;
  cancelled: number;
  all: number;
  /** Active orders per stage under every filter but status and stage. */
  stages: Record<OrderStage, number>;
}
export interface OrderListPage {
  items: OrderListItem[];
  meta: PaginationMeta;
  /** Tab counts under every filter but status. */
  totals: OrderListTotals;
}
/** `GET /projects/summary` — the farm's active orders, never the list's filters. */
export interface OrdersSummary {
  active: number;
  overdue: number;
  urgent: number;
  printing: number;
  queued: number;
  remaining: number;
  all_covered: number;
  /** WS-13 E1 OR1 — active orders at the «qc» stage; not `all_covered`. */
  qc: number;
}
/** `GET /projects/nav-badges` — the sidebar's counts for the Projects section. */
export interface ProjectsNavBadges {
  active_orders: number | null;
  /** Active catalog products still in draft (spec workshop-product-catalog, rule 18). */
  draft_products: number | null;
  /** Finished-goods positions whose free quantity is under their minimum (spec workshop-finished-goods,
   *  rule 22); null without the stock's read (WS-13 E13 O12). */
  stock_below_min?: number | null;
}
/** One category of the catalog's panel — how many products it holds under the list's filters. */
export interface ProductCategoryCount {
  id: number;
  name: string;
  count: number;
}
export interface ProductListPage {
  items: ProductListItem[];
  meta: PaginationMeta;
  /** Counts under every filter but the category; a category with none is absent. */
  categories: ProductCategoryCount[];
  uncategorized: number;
  /** WS-13 E8 G01 — every filter but the category: what «All products» shows. */
  all_categories: number;
  /** WS-13 E1 PC6 — every catalogue product, whatever the filters. */
  catalog_total: number;
}
export interface CustomerListPage {
  items: Customer[];
  meta: PaginationMeta;
}

function pagedSearchParams(qs: URLSearchParams, params: PagedListParams): URLSearchParams {
  qs.set('page', String(params.page ?? 1));
  if (params.all) qs.set('all', 'true');
  else if (params.per_page) qs.set('per_page', String(params.per_page));
  if (params.q) qs.set('q', params.q);
  if (params.sort_by) qs.set('sort_by', params.sort_by);
  return qs;
}

// ---- the orders' board and deadlines views (spec workshop-order-views) ----

/** The filters every orders view shares (rule 2) — the list's, minus status, stage and page. */
export interface OrderViewFilters {
  customer_id?: number;
  responsible_id?: number;
  q?: string;
}
/** An order's archive printing now — what the «Printing» tile counts (spec workshop-order-queue). */
export interface OrderQueuePrinting {
  auto_eject?: boolean;
  auto_eject_settings?: AutoEjectSettings;
  archive_id: number;
  printer_id: number | null;
  printer_name: string | null;
  name: string;
  project_line_id: number | null;
}
/** `GET /projects/{id}/queue` — both queue tiers of one order, the rows the tiles count. */
export interface OrderQueueTiers {
  printing: OrderQueuePrinting[];
  pending: PrintQueueItem[];
  awaiting: AutoQueueItem[];
}
/** One kanban column: the cards shown and how many the column holds. */
export interface OrderBoardColumn {
  items: OrderListItem[];
  total: number;
}
/** `GET /projects/board` — three active stages and the latest completed orders. */
export interface OrderBoard {
  prep: OrderBoardColumn;
  printing: OrderBoardColumn;
  qc: OrderBoardColumn;
  done: OrderBoardColumn;
}
/** An order due inside the window; `late` is the server's verdict, never recomputed here. */
export interface DeadlineOrder {
  order: OrderListItem;
  eta: string | null;
  late: boolean;
  /** WS-13 E7 H01 — why the estimate is not whole (`[]` = whole); `null` for an order
   *  that is not active. Non-empty = «partial», also beside an admitted `eta`. */
  estimate_reasons: EstimateReason[] | null;
}
/** An active order whose forecast lands in the window while its deadline does not. */
export interface EtaMark {
  id: number;
  code: string;
  name: string;
  eta: string;
}
export type AttentionReason = 'overdue' | 'late_eta' | 'partial' | 'no_due';
export interface AttentionOrder {
  order: OrderListItem;
  reason: AttentionReason;
  eta: string | null;
  estimate_reasons: EstimateReason[] | null;
}
/** `GET /projects/deadlines` — `start` is a date (`YYYY-MM-DD`), `eta` an instant. */
export interface OrderDeadlines {
  start: string;
  days: number;
  due: DeadlineOrder[];
  eta_marks: EtaMark[];
  attention: AttentionOrder[];
}

function orderViewQuery(filters: OrderViewFilters, extra: Record<string, string> = {}): URLSearchParams {
  const qs = new URLSearchParams(extra);
  if (filters.customer_id != null) qs.set('customer_id', String(filters.customer_id));
  if (filters.responsible_id != null) qs.set('responsible_id', String(filters.responsible_id));
  if (filters.q) qs.set('q', filters.q);
  return qs;
}

// ---- the print plan (pass 3) ----
//
// One contiguous block mirroring `backend/app/schemas/project.py`'s own plan
// block. Every `part_id → count` map the engine speaks in becomes a list of
// `PlanPartCount` on the wire, sorted by part id, with the names resolved by
// the route.

/** One part, counted. */
export interface PlanPartCount {
  part_id: number;
  name: string;
  count: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/**
 * One plate of the plan, printed `count` times.
 *
 * ⚠️ `print_time_seconds` / `filament_used_grams` / `cost` are **per print** —
 * `count` is the multiplier, which is what lets the block redo the arithmetic
 * while the operator edits the count. `useful`, by contrast, is **aggregated
 * over the row's prints** and clipped to what was still outstanding at each
 * pick, so it is NOT the plate's per-print yield: see `planMath.ts`.
 */
export interface PlanRow {
  line_token?: string | null;
  entry_id?: string | null;
  source_token?: string | null;
  target_printer_id?: number | null;
  manual?: boolean;
  protected_count?: number;
  issue?: string | null;
  /** `ProductPlate.id` — NOT the slicer's plate index. */
  plate_id: number;
  library_file_id: number;
  /** 0 means the whole file rather than a numbered plate. */
  plate_index: number;
  /** null with `hidden` for a file the library would not show the reader (WS-13 E1
   *  LV5) — the plate's ids and figures are the plan's all the same. */
  filename: string | null;
  /** The server's answer for a planned row; a plate the operator added by hand
   *  carries its plate list's own (WS-13 E1 CL2 / CL6). Nothing that needs the
   *  file is offered for a hidden plate. */
  hidden: boolean;
  count: number;
  useful: PlanPartCount[];
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  cost: number | null;
  /** Sliced, but the file carries no estimate — the plate was ranked on its
   *  useful count alone. */
  time_unknown: boolean;
  /** The short printer-model name this plate's file was sliced for, or null
   *  when the file names none — which is "we do not know", never "any". */
  printer_model: string | null;
  /** The line's other candidate plates that make exactly the same counted
   *  parts. Empty is the ordinary case; see `PlanAlternative`. */
  alternatives: PlanAlternative[];
}

/**
 * Another plate of the row's line that makes exactly the same counted parts.
 *
 * The same part is routinely sliced once per printer model — two files, one
 * yield — and the engine's greedy picks one of them, so the other file used to
 * be invisible in the plan block. The block offers these as a file switch on
 * the row, preselects the one whose `printer_model` matches the printer being
 * sent to, and can split the row's count across them: the auto-queue routes an
 * item by `target_model`, including an explicitly chosen compatible model.
 *
 * ⚠️ The figures are **per print**, like a row's. There is deliberately no
 * count: the counted yield is identical by construction, so the row's count is
 * the count whichever file is chosen — only the time, the weight and the cost
 * move with the switch.
 */
export interface PlanAlternative {
  source_token?: string | null;
  /** `ProductPlate.id`. */
  plate_id: number;
  library_file_id: number;
  /** 0 means the whole file rather than a numbered plate. */
  plate_index: number;
  /** null with `hidden`, exactly as on the row (WS-13 E1 LV5). */
  filename: string | null;
  hidden: boolean;
  printer_model: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  cost: number | null;
  time_unknown: boolean;
}

export interface LinePlan {
  line_id: number;
  product_id: number;
  product_name: string;
  material: string | null;
  /** Non-zero entries only. */
  outstanding_before: PlanPartCount[];
  rows: PlanRow[];
  /** Non-zero entries only. */
  surplus_after: PlanPartCount[];
  /** Parts still outstanding that no candidate plate yields at all — the count
   *  is what is missing, and there is nothing to print for it yet. */
  unsatisfiable: PlanPartCount[];
  /** `ProductPlate` ids eligible for this line. */
  candidates: number[];
  /** `ProductPlate` ids skipped because they are not sliced. */
  not_sliced: number[];
  /** This line's pending, unassigned auto-queue rows — the Rebalance button shows off it.
   *  Optional: a server that predates the field says nothing, which reads as 0. */
  pending_auto_prints?: number;
}

export interface PlanTotals {
  prints: number;
  /** null as soon as ONE row has no estimate. */
  print_time_seconds: number | null;
  filament_used_grams: number;
  /** null when the farm has no filament rate. */
  cost: number | null;
  /** WS-13 E1 OR9 — Σ the lines' rows: the «Print plan» tab's badge. */
  rows: number;
}

export interface OrderPrintOptionsResponse {
  overrides: Record<string, PrintDialogOptions>;
  models: Array<{
    model: string;
    capabilities: {
      known: boolean;
      supported: Partial<Record<keyof PrintDialogOptions, boolean>>;
      auto: { bed_levelling: boolean; flow_cali: boolean; nozzle_offset_cali: boolean };
    };
    inherited: PrintDialogOptions;
    options: PrintDialogOptions;
    custom: boolean;
  }>;
}

export interface OrderPlan {
  mode?: 'recommendation' | 'working';
  working_revision?: number | null;
  inputs_token?: string | null;
  lines: LinePlan[];
  totals: PlanTotals;
  /** The engine's iteration guard stopped the covering, so these rows are a
   *  PREFIX of the plan: printing all of them still leaves work. Optional
   *  because a server that predates the flag says nothing, which reads the
   *  same as "not truncated". */
  truncated?: boolean;
}

/**
 * One order a plate could be filed under, and the line it would land on.
 *
 * The list arrives ranked — the orders that still need the plate first, then by
 * priority, deadline and age — so a picker renders it in the order given and
 * does NOT re-sort. `outstanding_prints` is prints of THIS plate, and it is the
 * order plan's own number, so the dialog and the plan block never disagree; `0`
 * means the line is already covered and stays choosable, because printing ahead
 * is legitimate.
 *
 * ⚠️ One ORDER can appear twice, on two lines of two different products that
 * both hold the plate — which is why the label needs `product_name` as well.
 * `priority` is a rank (0 = low … 3 = urgent), not the stored word; nothing has
 * to display it.
 */
export interface OrderCandidate {
  project_id: number;
  project_code: string;
  project_name: string;
  project_line_id: number;
  product_id: number;
  product_name: string;
  outstanding_prints: number;
  priority: number;
  deadline: string | null;
  created_at: string;
  /** The line's own material, or null for a line that takes any. One ORDER can
   *  appear several times — every line whose product holds this plate and whose
   *  material accepts it is offered — so this is what tells two of them apart. */
  line_material: string | null;
  /** What tells two lines apart when the material cannot — lines of one product in one
   *  material whose kits differ (WS-13 E13 H01): names only, captioned by `lineConfigLabel`. */
  line_mode: LineMode;
  line_configuration: LineConfiguration;
}

export interface PlanEnqueueItem {
  /** `ProductPlate.id`. */
  plate_id: number;
  /** 1…999, server-validated. */
  count: number;
  line_id: number;
}

// ---- orders from files (spec 2026-09-06) ----

export interface PartsPreviewPlate { plate_index: number; sliced: boolean; print_time_seconds: number | null }
export interface PartsPreviewFile { id: number; filename: string; sliced_for_model: string | null; plates: PartsPreviewPlate[] }
export interface PartsPreviewYield { library_file_id: number; plate_index: number; count: number }
export interface PartsPreviewPart { name_key: string; name: string; yields: PartsPreviewYield[] }
export interface PartsPreviewCatalogProduct {
  id: number;
  name: string;
  parts: { id: number; name: string; qty_per_unit: number }[];
}
export interface PartsPreview {
  files: PartsPreviewFile[];
  parts: PartsPreviewPart[];
  /** The one catalogue product linking EVERY selected file, else null. */
  catalog_product: PartsPreviewCatalogProduct | null;
}

export type OrderFromFilesRequest =
  | { kind: 'job'; name: string; file_ids: number[]; targets: Record<string, number> }
  | { kind: 'catalog'; name: string; product_id: number; file_ids: number[]; quantity: number }
  | { kind: 'plates'; library_file_id: number; plates: { plate_index: number; copies: number }[]; name?: string };

/** `auto` = the auto-queue distributor picks the printer; `printer` = that
 *  printer's own queue. Naming a printer is a ROUTING choice, never a dispatch
 *  one — nothing here or downstream asks whether it is ready.
 *
 *  ⚠️ A union, not one shape with an optional id: the server's own validator
 *  422s a `printer` target with no `printer_id` and an `auto` target that names
 *  one, and a type that admits both pairings only lets the mistake reach it.
 *
 *  ⚠️ **`printer` is served by the API and by nothing in the UI**, and that is
 *  the ruling, not an omission. `PlanBlock` always sends `kind: 'auto'`: the
 *  block plans a whole ORDER, and a picker on its "whole plan to queue" button
 *  would pin every line of it to one machine — the question the auto-queue
 *  distributor exists to answer. A single plate does have a per-row way to a
 *  named printer ("to printer…", which opens `PrintModal` on its printer leg),
 *  so the arm here is for API clients driving the plan endpoint directly. */
export type PlanEnqueueTarget = { kind: 'auto' } | { kind: 'printer'; printer_id: number };

export interface PlanEnqueueRequest {
  items: PlanEnqueueItem[];
  target: PlanEnqueueTarget;
}

export interface PlanEnqueueCreated {
  line_id: number;
  plate_id: number;
  queue_item_ids: number[];
}

export interface PlanEnqueueResponse {
  created: PlanEnqueueCreated[];
}

export interface RebalanceSkipped {
  item_id: number;
  /** One of the backend's closed list — translated under `autoQueue.rebalance.skipped.<reason>`. */
  reason: string;
}

export interface RebalanceResult {
  converted: number;
  created: number;
  cancelled: number;
  moved_parts: number;
  skipped: RebalanceSkipped[];
}

/** The server's own bound on `POST /auto-queue/rebalance`: `item_ids` is
 * validated as 1..64, so a longer selection is sent as several requests. */
const REBALANCE_CHUNK = 64;

// ---- customers ----

/** What the list endpoint computes — one grouped query, nothing archive-derived. */
export interface CustomerListFigures {
  projects: number;
  active: number;
  completed: number;
  cancelled: number;
  total_price: number;
}

/** `GET /customers/summary` — the customers page's tiles; cancelled orders are not in the total. */
export interface CustomersSummary {
  customers: number;
  /** Customers of kind `regular`. */
  regular: number;
  with_active: number | null;
  active_orders: number | null;
  total_price: number | null;
}

/** The detail endpoint's superset. Reading a list row for `printed` is the
 *  mistake this split exists to make visible. */
export interface CustomerFigures extends CustomerListFigures {
  /** `ordered` / `printed` / `covered_units` leave cancelled orders out; `total_cost` counts every order. */
  ordered: number;
  printed: number;
  covered_units: number;
  total_cost: number;
}

export type CustomerKind = 'company' | 'regular' | 'private';
/** Every kind, in the order the form and the filter offer them. */
export const CUSTOMER_KINDS: CustomerKind[] = ['company', 'regular', 'private'];

/** One contact; a customer's `contacts[0]` is its main contact (spec workshop-customers, rule 12). */
export interface CustomerContact {
  id: number;
  code: string;
  name: string | null;
  role: string | null;
  phone: string | null;
  email: string | null;
  city: string | null;
  delivery_method_id: number | null;
  /** Read through the join — a renamed method is renamed everywhere. */
  delivery_method_name: string | null;
  delivery_details: string | null;
  note: string | null;
  /** Orders naming this contact — the form warns before removing it. */
  orders_count: number | null;
}

/** A row of the customer form: `id` updates that contact, no `id` creates one. */
export interface CustomerContactInput {
  id?: number;
  name?: string | null;
  role?: string | null;
  phone?: string | null;
  email?: string | null;
  city?: string | null;
  delivery_method_id?: number | null;
  delivery_details?: string | null;
  note?: string | null;
}

/** `GET /delivery-methods` — the reference a contact's delivery picks from. */
export interface DeliveryMethod {
  id: number;
  name: string;
  position: number;
  /** Contacts that pick it — such a method cannot be deleted. */
  contacts_count: number;
}

export interface Customer {
  id: number;
  code: string;
  name: string;
  kind: CustomerKind;
  notes: string | null;
  created_at: string;
  updated_at: string;
  contacts: CustomerContact[];
  figures: CustomerListFigures | CustomerFigures | null;
}

export interface CustomerCreate {
  name: string;
  kind?: CustomerKind;
  notes?: string | null;
  contacts?: CustomerContactInput[];
  /** A namesake made knowingly — after the server's `name_taken` warning (WS-13 E11 A01). */
  allow_duplicate_name?: boolean;
}

export interface CustomerUpdate {
  name?: string;
  kind?: CustomerKind;
  notes?: string | null;
  /** Sent whole; a contact missing from the list is removed. */
  contacts?: CustomerContactInput[];
  /** The contacts the form showed: only they are removed by their absence (spec issue-recipient-as-contact). */
  known_contact_ids?: number[];
  /** Renaming onto a namesake knowingly — after the server's `name_taken` warning. */
  allow_duplicate_name?: boolean;
}

// ---- products ----

/** A printed part is produced by a plate; a purchased one is bought, and is
 *  what the order's procurement list is made of. */
export type ProductPartKind = 'printed' | 'purchased';

/** Lightweight product reference embedded in library file/folder responses —
 *  enough to render a chip without a follow-up fetch. */
export interface ProductRef {
  id: number;
  name: string;
  is_active: boolean;
}

/** A part's effective picture (spec part-thumbnails §10.2). `v` is its identity; the URL carries it. */
export interface PartImageRef {
  kind: 'photo' | 'render';
  status: 'ready' | 'pending';
  v: string | null;
}

/** One part of the batch picture read (spec procurement-stock-images R4): the part's own product and
 *  its picture, off one row. A part that does not exist has neither. */
export interface PartImageMeta {
  part_id: number;
  product_id: number | null;
  image: PartImageRef | null;
}

/** One plate object's picture — the editor's gallery and the unassigned chips (spec §11.3). */
export interface InstanceImageRef {
  library_file_id: number;
  plate_index: number;
  identify_id: number;
  status: 'ready' | 'pending' | 'missing' | 'skipped';
  v: string | null;
}

export interface PartImageInstanceKey {
  library_file_id: number;
  plate_index: number;
  identify_id: number;
}

export type PartImagePinReason = 'file_unlinked' | 'file_trashed' | 'object_gone' | 'not_this_part' | 'not_rendered';

/** What the operator chose and whether it still holds (spec §10.4) — on the editor's answers only. */
export interface PartImageChoice {
  source: 'auto' | 'instance' | 'photo';
  instance: PartImageInstanceKey | null;
  pin: { valid: boolean; reason: PartImagePinReason | null } | null;
  photo: { present: boolean } | null;
}

/** An instance of the part on a linked plate (spec §11.2); `filename` is null for a file you may not see. */
export interface PartImageCandidate {
  library_file_id: number;
  filename: string | null;
  hidden: boolean;
  plate_index: number;
  identify_id: number;
  method: string | null;
  reason: string | null;
  plate_status: 'none' | 'pending' | 'ready' | 'failed' | 'unavailable';
  v: string | null;
  pinned: boolean;
}

export type PartImageSize = 'sm' | 'lg';

/** The active orders whose lines still want a part (spec part-delete-removes-from-orders).
 *  `orders` is null for a caller who may not read orders – the count alone says the delete
 *  reaches orders. `quantity` – of the part over the order's lines; `blocked` – why a line
 *  of the order refuses the removal (its stock has moved; a parts line of this part alone). */
export interface PartOrders {
  count: number;
  orders:
    | {
        project_id: number;
        code: string;
        name: string;
        quantity: number;
        blocked?: 'stock_moved' | 'parts_alone' | null;
      }[]
    | null;
}

/** How a part is printed, as its source says (spec drukarmy-orders). Shown and kept, never applied by itself. */
export interface PartPrintParams {
  layer_height: number | null;
  wall_loops: number | null;
  top_layers: number | null;
  bottom_layers: number | null;
  infill_percent: number | null;
  infill_type: string | null;
  supports: boolean | null;
  materials: string[] | null;
  nozzles: string[] | null;
  color: string | null;
  print_minutes: number | null;
  weight_g: number | null;
  supports_g: number | null;
  notes: string | null;
  /** What was said and could not be read, by the names above, as it came. */
  unread: Record<string, string>;
  /** `infill_number` – the type of infill it named by its number only. */
  source: { from: string; updated_at: string | null; infill_number?: number | null } | null;
}

/** The section «Print parameters» as a person saves it, the whole of it; `null` – not said. */
export interface PartPrintParamsIn
  extends Pick<
    PartPrintParams,
    | 'layer_height' | 'wall_loops' | 'top_layers' | 'bottom_layers' | 'infill_percent' | 'infill_type'
    | 'supports' | 'materials' | 'color' | 'notes'
  > {
  /** Diameters. */
  nozzles: number[] | null;
  /** The fields whose unread words stay. */
  keep_unread: string[];
}

/** Why a model of a part cannot be assembled now. */
export type PrintFileProblem = 'loading' | 'not_loaded' | 'hidden' | 'too_large' | 'no_step';
/** The worst of the parts: no plate makes one of them, a project does and is not sliced, a sliced file does. */
export type PrintGroupState = 'no_plate' | 'assembled' | 'sliced';

/** A model a part is assembled of; `null` for its number and name – this person may not see it, or it is not here. */
export interface PrintGroupFile {
  library_file_id: number | null;
  name: string | null;
  /** `DrukArmyOrderFile.id`, of a file DrukArmy gave. */
  drukarmy_file: number | null;
  /** Copies of it per kit; on a parts line, copies to print. */
  count: number;
  size: number | null;
  problem: PrintFileProblem | null;
  /** DrukArmy has another version than the library. */
  newer: boolean;
  /** What DrukArmy asks for it, when the product says otherwise. */
  asked: PartPrintParams | null;
}

export interface PrintGroupPart {
  part_id: number;
  name: string;
  image?: PartImageRef | null;
  per: number;
  /** Copies nobody has printed, is printing or has queued: the plan's own figure. */
  left: number;
  state: PrintGroupState;
  /** Beside `no_plate`: it is made in these only, and the line takes none of them. */
  wrong_material: string[];
  files: PrintGroupFile[];
  /** Files of it that get no copies: DrukArmy counts them otherwise than the order does. */
  others: string[];
}

/** A file that makes the group's parts already, and how it differs from what was asked. */
export interface PrintGroupPlate {
  library_file_id: number | null;
  name: string | null;
  hidden: boolean;
  state: 'assembled' | 'sliced';
  counts: Record<string, number>;
  layer: number | null;
  materials: string[];
  outdated: boolean;
}

/** Parts of one line that one project can hold: the same is asked for them all. */
export interface PrintGroup {
  key: string;
  number: number;
  params: PartPrintParams | null;
  /** DrukArmy gave the infill's type as a number only. */
  infill_unread: boolean;
  state: PrintGroupState;
  parts: PrintGroupPart[];
  plates: PrintGroupPlate[];
}

export interface LinePrintGroups {
  line_id: number;
  product_id: number;
  product_name: string;
  variant: string | null;
  mode: 'product' | 'parts';
  material: string | null;
  /** Whose the hidden files are, when somebody took them from DrukArmy. */
  files_with: string | null;
  groups: PrintGroup[];
  /** Parts of the kit without a model to assemble. */
  no_model: number[];
}

export interface OrderPrintGroups {
  order_code: string;
  active: boolean;
  lines: LinePrintGroups[];
}

export interface ProductPart {
  /** Additional printed parts, rounded up once over an order line. */
  extra_percent?: number;
  id: number;
  composition_identity?: string | null;
  kind: ProductPartKind;
  name: string;
  /** Normalised name the plate walk matches on. */
  name_key: string;
  qty_per_unit: number;
  /** Extra keys that also mean this part. Never null. */
  aliases: string[];
  /** True when the part was discovered from a plate rather than typed. */
  auto: boolean;
  unit_price: number | null;
  sourcing_url: string | null;
  remarks: string | null;
  sort_order: number;
  /** «Не рахувати» — not a part of the product at all (a test cube, an object of another
   *  plate): no shelf, no need, and no line may want it. Only with `qty_per_unit = 0`; a
   *  zero without it is a part out of the kit, with a shelf (spec
   *  workshop-order-issue-followups, rule 34). */
  ignored: boolean;
  /** What is on the shelf for this part (pass 8) — a SUM over the ledger, never
   *  a column, poured in by every route that answers with a part. `0` for a
   *  part that holds no stock and for one that is not counted at all (purchased,
   *  or marked «не рахувати»); the two read alike here on purpose, because both
   *  mean "nothing to take".
   *
   *  ⚠️ **Not what the stock SECTION reads.** «Вільний залишок» asks
   *  `GET /products/{id}/stock` (`useProductStock`), which answers the shelf,
   *  `kits_available` and the ledger in one request. This field is here for the
   *  routes that answer with a single part — creating one, editing one, merging
   *  two — where the caller has a part in hand and no stock response beside it.
   *  Rendering a product's shelf out of these would be a second reading of the
   *  same ledger, one part at a time. */
  stock_balance: number | null;
  /** The options this part is bound to, across the product's variant groups, ascending;
   *  `[]` for a part in every configuration. The part is in a kit when, in every group it
   *  has options in, the choice is one of them — «and» between groups, «or» within one
   *  (spec product-part-variant-combinations, п. 5). Name it with `partBinding.ts`. */
  variant_option_ids: number[];
  /** `option id → the part's own count` beside it, only the set ones; an option without one
   *  takes `qty_per_unit` (spec drukarmy-orders, §3). They all belong to one group. Always sent;
   *  read it through `basePer` / `partBinding.ownCounts`. */
  variant_option_counts?: Record<number, number>;
  print_params?: PartPrintParams | null;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
  /** The editor's state (spec part-thumbnails §10.4) — on the product page and the part's doors only. */
  image_choice?: PartImageChoice | null;
}

/** One option of a variant group, with what would refuse its delete. */
export interface VariantOption {
  id: number;
  name: string;
  position: number;
  /** Order lines that chose it. */
  lines_count: number | null;
  /** Parts bound to it. */
  parts_count: number;
  /** Finished-goods positions whose configuration chose it. */
  stock_count: number | null;
}

/** A choice an order makes once per unit — «Хвіст: прямий / кутовий». */
export interface VariantGroup {
  id: number;
  name: string;
  position: number;
  default_option_id: number | null;
  /** «Every value needs its own part»: only then does a chosen value no part of the kit names
   *  make a combination unorderable (spec product-part-variant-combinations, п. 10). */
  requires_part: boolean;
  options: VariantOption[];
  /** WS-13 E1 VR9 — what would refuse the group's delete, counted as the delete guard counts. */
  lines_count: number | null;
  stock_count: number | null;
  parts_count: number;
}

/** One option of a variants draft: an existing `id` (renamed in place) or a new `temp_id`. */
export interface VariantOptionDraft {
  id?: number;
  temp_id?: string;
  name: string;
}

/** One group of a variants draft; `default` names the standard option by id or temp_id. */
export interface VariantGroupDraft {
  id?: number;
  temp_id?: string;
  name: string;
  /** `null` only for an existing group whose stored standard is already `null` (WS-13 E10 A06). */
  default: number | string | null;
  /** «Every value needs its own part». Left out, an existing group keeps its mark and a new one is off. */
  requires_part?: boolean;
  options: VariantOptionDraft[];
}

/** `PUT /products/{id}/variants` — the whole draft, against the revision the page read. */
export interface VariantsApply {
  /** `Product.variants_revision` as the page read it. */
  revision: string;
  groups: VariantGroupDraft[];
}

export interface VariantGroupCreate {
  name: string;
  /** The first one is the standard. */
  options: string[];
  requires_part?: boolean;
}

export interface VariantGroupUpdate {
  name?: string;
  default_option_id?: number;
  position?: number;
  requires_part?: boolean;
}

export interface VariantOptionUpdate {
  name?: string;
  position?: number;
}

/** A configuration to count kits of — chosen option ids (other groups take
 *  their standard) and changed per-unit counts. */
export interface KitsConfiguration {
  options?: number[];
  counts?: Record<number, number>;
}

/** One group a part is bound in and its options there, as name snapshots in the groups'
 *  order — «Weight: 400, 600» (spec product-part-variant-combinations, п. 19). */
export interface ProductPartVariant {
  group: string;
  options: string[];
}

/**
 * Why a combination cannot be ordered, as name snapshots — the same reason the 409
 * `combination_unavailable` refusal carries; the sentence is composed by
 * `partBinding.reasonText`. `option_without_part` names its `group` and `option`
 * (`option: null` — nothing is chosen in a group without a standard option);
 * `part_not_sliced` names its `part`.
 */
export interface CombinationReason {
  code: 'option_without_part' | 'part_not_sliced';
  group: string | null;
  option: string | null;
  part: string | null;
}

/** What something of a product becomes in the other one: one it has, or a new one called `name`. */
export interface MergeTo {
  to: number | null;
  name?: string | null;
}

/** The answers about a merge, by number; *the second* is the product that goes. */
export interface MergeAnswers {
  /** The second's group → a group of the first. */
  groups: Record<number, MergeTo>;
  /** The second's option → an option of that group. */
  options: Record<number, MergeTo>;
  /** A group only the first has → which of its options all of the second is. */
  standing: Record<number, MergeTo>;
  /** A group of the second that becomes new → which option all of the first is. */
  first_as: Record<number, MergeTo>;
  /** The second's part → the first's; null – a new one. */
  parts: Record<number, number | null>;
  /** A part only the first has → does it enter the new options. */
  first_only: Record<number, boolean>;
}

export interface MergePart {
  id: number;
  name: string;
  kind: ProductPartKind;
  qty_per_unit: number;
  ignored: boolean;
  image: PartImageRef | null;
}

export interface MergeProduct {
  id: number;
  code: string;
  name: string;
  status: string;
  catalogue: boolean;
  groups: { id: number; name: string; options: { id: number; name: string }[] }[];
  parts: MergePart[];
}

export interface MergeChoice {
  group: string;
  option: string;
}

/** A line of the second product; `after` is null until everything is answered. */
export interface MergeOrder {
  project_id: number;
  code: string;
  name: string;
  line_id: number;
  mode: LineMode;
  quantity: number;
  before: MergeChoice[];
  after: MergeChoice[] | null;
  /** The order's plan will ask to look at an entry again. */
  plan_review: boolean;
  /** PrintArmy's number of the take, and what the order will ask for once both are one product. */
  asks_taken: MergeTaken | null;
}

export interface MergeTaken {
  taken: number;
  ordered: number;
  /** How many lines of the order ask for that. */
  lines: number;
}

/** What a new order gets otherwise than before. */
export interface MergeDifference {
  kind: 'count' | 'enters_first' | 'extra' | 'closed' | 'unmarked';
  part_id: number | null;
  part: string | null;
  group: string | null;
  option: string | null;
  where: { group: string; options: string[] }[];
  was: number | null;
  will: number | null;
  reason: CombinationReason['code'] | null;
}

/** What a merge will do. Orders and stock are null for who may not see them, with how many there are. */
export interface ProductMergePreview {
  first: MergeProduct;
  second: MergeProduct;
  /** Every question with its answer – the person's, else BamDude's; an unanswered one is absent. */
  answers: MergeAnswers;
  /** Why BamDude suggests its own, by the question: `option:23`. */
  because: Record<string, string>;
  asked: Record<keyof MergeAnswers, number[]>;
  /** The second's part → the first's it cannot be told apart from. */
  forced: Record<number, number>;
  problems: { code: 'unanswered' | 'name_empty' | 'name_taken' | 'two_into_one'; field: string }[];
  refusals: { code: string; message: string }[];
  orders_count: number;
  orders: MergeOrder[] | null;
  /** Orders without the second product whose take was made for it. */
  takes: { project_id: number; code: string; name: string; asks_taken: MergeTaken }[] | null;
  stock_count: number;
  stock: { id: number; code: string; on_hand: number; before: MergeChoice[]; after: MergeChoice[] | null }[] | null;
  parts_stock: { part_id: number; name: string; first: number; second: number }[] | null;
  /** `after` empty – the first's own SKU, null – the SKU goes. */
  skus: {
    sku: string;
    before: MergeChoice[];
    after: MergeChoice[] | null;
    reason: 'place_taken' | 'changes_first' | 'ambiguous' | null;
  }[];
  reads_as: string | null;
  files: { added: number; shared: number; folders: number };
  /** `missing` – the second's files that are not on the disk. */
  card: { filled: string[]; dropped: string[]; notes_added: boolean; attachments: number; missing: number };
  /** The parts of both: what one takes of the second's, and what of that one goes for good. */
  pairs: { part_id: number; part: string; filled: string[]; dropped: string[] }[];
  differences: MergeDifference[];
  /** The rights the reader lacks. */
  needs: string[];
  can_merge: boolean;
  /** Names what was shown; the merge is refused when it is another by then. */
  revision: string;
}

/** One group's value in a combination. */
export interface CombinationChoice {
  group_id: number;
  group: string;
  option_id: number;
  option: string;
}

/** A SKU of a combination: the options it names, in the groups' order; a group it leaves out
 *  takes any value (spec workshop-variant-skus, rule 2). */
export interface ProductSku {
  id: number;
  sku: string;
  options: CombinationChoice[];
}

export interface ProductSkuWrite {
  sku: string;
  option_ids: number[];
}

/** One combination of the table: a value of every group, in the groups' order. */
export interface CombinationRow {
  choices: CombinationChoice[];
  available: boolean;
  reasons: CombinationReason[];
  /** Of an available one: options nothing is made for, in groups not marked «every value needs its
   *  own part». They close nothing. */
  notes?: CombinationReason[];
}

/** Which combinations the table's page holds. */
export type CombinationsState = 'all' | 'available' | 'unavailable';

/** `GET /products/{id}/combinations` — one page; `total` counts the combinations the
 *  `state` filter keeps (0 for a product without groups), groups by position, the last
 *  group fastest. `available_total` / `unavailable_total` count both kinds whatever the
 *  filter; `null` for a product too large to count, which the server answers unfiltered. */
export interface ProductCombinationsPage {
  total: number;
  page: number;
  items: CombinationRow[];
  available_total: number | null;
  unavailable_total: number | null;
}

/** One value of one group beside a choice: `here` — with the other groups as chosen;
 *  `anywhere` — in at least one available combination, `null` (unknown) past the server's
 *  enumeration cap. */
export interface CombinationOptionState {
  group_id: number;
  option_id: number;
  available_here: boolean;
  available_anywhere: boolean | null;
}

/** `POST /products/{id}/combination` — is the choice available, why not, and every value
 *  of every group in the table's order. A product without groups: available, no options. */
export interface CombinationState {
  available: boolean;
  reasons: CombinationReason[];
  options: CombinationOptionState[];
}

export interface ProductPartCreate {
  /** Additional printed parts, rounded up once over an order line. */
  extra_percent?: number;
  kind: ProductPartKind;
  name: string;
  qty_per_unit?: number;
  /** «Не рахувати» — only with a zero (the server answers 422 otherwise). */
  ignored?: boolean;
  unit_price?: number | null;
  sourcing_url?: string | null;
  remarks?: string | null;
  /** A printed part's whole alias list — its own key always stays (WS-13 E10 A05). */
  aliases?: string[] | null;
  /** Created already bound to these options (A05); `[]` — always in the kit. */
  variant_option_ids?: number[];
  /** Own counts beside the bound options, `option id → count` (1 to 9999, one group). */
  variant_option_counts?: Record<number, number>;
  print_params?: PartPrintParamsIn;
  /** Other printed parts of the product that are printed the same way from now on. */
  same_params_for?: number[];
}

export interface ProductPartUpdate {
  /** Additional printed parts, rounded up once over an order line. */
  extra_percent?: number;
  name?: string;
  qty_per_unit?: number;
  unit_price?: number | null;
  sourcing_url?: string | null;
  remarks?: string | null;
  sort_order?: number;
  /** Absent — unchanged; a list — the whole binding (`[]` — always in the kit). */
  variant_option_ids?: number[];
  /** Absent — an option that stays bound keeps its count; a map — the whole set (`{}` — none). */
  variant_option_counts?: Record<number, number>;
  /** «Не рахувати» — 422 on a part in the kit, 409 while it holds stock or is ordered. */
  ignored?: boolean;
  /** Absent or `null` — unchanged; a list — the whole list, own key kept (A05). */
  aliases?: string[] | null;
  /** The list the person edited: what the part got since stays, what it lost since does not come back. */
  aliases_seen?: string[];
  /** Absent – unchanged. */
  print_params?: PartPrintParamsIn;
  /** Other printed parts of the product that are printed the same way from now on. */
  same_params_for?: number[];
}

export interface PlateYieldEntry {
  part_id: number;
  name: string;
  count: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** An object on the plate that matches no part yet — the prompt to add one. */
export interface PlateUnassignedEntry {
  name_key: string;
  count: number;
  /** The first object of the name on this plate (part thumbnails E4, D2); null when the file has no ids. */
  identify_id?: number | null;
  /** That object's picture; always sent, optional until a surface reads it. */
  image?: InstanceImageRef | null;
}

export interface PlateRecipe {
  id: number;
  library_file_id: number;
  /** 0 means the whole file rather than a numbered plate. */
  plate_index: number;
  /** null with `hidden` for a file the caller may not open in the library (WS-13 E1
   *  K5); the plate's numbers are still the product's. */
  filename: string | null;
  hidden: boolean;
  sliced: boolean;
  /** `yield` is the wire name — a JS keyword only inside a generator, so it
   *  is a legal property here. */
  yield: PlateYieldEntry[];
  unassigned: PlateUnassignedEntry[];
  materials: string[];
  colors: string[];
  /** The model the plate was sliced for, normalised (`X1C`); null when the file says nothing. */
  printer_model: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
}

/** One plate a part can be printed from (WS-13 E1 PS1) — `filename` / folder null with
 *  `hidden` for a file the caller may not open. */
export interface PartSource {
  plate_id: number;
  library_file_id: number;
  filename: string | null;
  folder_id: number | null;
  folder_name: string | null;
  hidden: boolean;
  plate_index: number;
  printer_model: string | null;
  sliced: boolean;
  yield: number;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  /** The first sliced source, in the plan's order. */
  recommended: boolean;
}

/** What a part's sources add up to (PS2): `yield_*` over the sliced ones, hidden included. */
export interface PartSourcesSummary {
  sources: PartSource[];
  has_sliced_source: boolean;
  yield_min: number | null;
  yield_max: number | null;
  hidden_sources: number;
}

/** `GET /products/{id}/sources` — every printed part's sources (PS6). */
export interface ProductSources {
  parts: (PartSourcesSummary & { part_id: number })[];
}

/** One file linked to the product, with its plates (PS7). */
export interface ProductFileGroup {
  library_file_id: number;
  filename: string | null;
  hidden: boolean;
  folder_id: number | null;
  folder_name: string | null;
  file_type: string | null;
  /** A container a plan can use (3MF / gcode); STL / STEP must be sliced first. */
  plan_eligible: boolean;
  printer_model: string | null;
  sliced_any: boolean;
  plates: PlateRecipe[];
  /** WS-13 E9 A03 — a 3MF container (`.3mf`, case aside): what a card is re-read from. */
  is_3mf: boolean;
  /** WS-13 E9 A03 — the file sits in a folder linked to the product NOW; it is unlinked
   *  through that folder (the server keeps no history of how a file joined). */
  in_linked_folder: boolean;
  /** Waiting jobs of this file still on a previous version (spec library-file-new-version §5); null while a share's hash may be stale. */
  version_lag?: VersionLag | null;
}

/** WS-13 E9 A03 — one folder linked to the product; named for any library reader. */
export interface ProductFolderRef {
  folder_id: number;
  name: string | null;
  hidden: boolean;
}

/** `GET /products/{id}/files` — every linked file outside the trash (PS7), and the linked folders (A03). */
export interface ProductFileGroups {
  files: ProductFileGroup[];
  hidden_files: number;
  folders: ProductFolderRef[];
}

/** WS-13 E9 A02 — one line of the filtering product in an order of the list. */
export interface ProductLineRef {
  line_id: number;
  mode: LineMode;
  quantity: number;
  configuration: LineConfiguration;
}

/** `GET /products/{id}/estimate` — one standard unit from scratch, in whole plates (ES). */
export interface ProductEstimate {
  prints: number;
  print_time_seconds: number | null;
  /** The known part — a row without grams adds nothing and is a reason. */
  filament_grams: number;
  /** null without a filament rate (the farm's setting, never a reason). */
  filament_cost: number | null;
  surplus: { part_id: number; name: string; count: number }[];
  purchased_cost: number | null;
  purchased_known_cost: number;
  purchased_partial: boolean;
  /** Exactly «no reasons». */
  complete: boolean;
  reasons: EstimateReason[];
}

/** The four buckets a product attachment sits in. `pictures` IS the gallery;
 *  the other three are the attachments section, and nothing is ever in both. */
export type AttachmentCategory = 'pictures' | 'bom_docs' | 'assembly' | 'other';

/**
 * One typed attachment — the JSON entry on the product row, its bytes on disk.
 *
 * `source` says whose it is: a `3mf` entry was read out of `source_file_id` and
 * is REPLACED wholesale when that file is re-read, while `manual` (uploaded
 * here) and `import` (restored from an export ZIP) entries are the operator's
 * and are never touched by a fill.
 */
export interface ProductAttachment {
  category: AttachmentCategory;
  filename: string;
  original_name: string;
  size: number;
  sort_order: number;
  source: 'manual' | '3mf' | 'import';
  source_file_id: number | null;
  uploaded_at: string | null;
}

/** Who made the product exist — see backend `models.product.ProductOrigin`. */
export type ProductOrigin = 'catalog' | 'adhoc_job' | 'adhoc_plate';

/** `draft` until the operator says a product is ready to print (spec workshop-product-catalog). */
export type ProductStatus = 'draft' | 'ready';
/** An entry of the category directory (`GET /product-categories`). */
export interface ProductCategory {
  id: number;
  name: string;
  products_count: number;
}
export interface ProductCategoryRef {
  id: number;
  name: string;
}
/** The values the catalog's filters offer (`GET /products/facets`). */
export interface ProductFacets {
  materials: string[];
  colors: string[];
  models: string[];
}

/** A catalog row's variant group (WS-13 E5 H01). */
export interface ListVariantGroup {
  id: number;
  name: string;
  default_option_id: number | null;
  options: { id: number; name: string }[];
}

export interface ProductListItem {
  id: number;
  code: string;
  name: string;
  is_active: boolean;
  sku: string | null;
  /** The SKUs of its combinations; `sku` is the product's own. */
  combination_skus?: string[];
  version: string | null;
  category: ProductCategoryRef | null;
  status: ProductStatus;
  origin: ProductOrigin;
  origin_file_id: number | null;
  origin_plate_index: number | null;
  cover_image_filename: string | null;
  /** The EFFECTIVE cover — the explicit column OR the first picture. A card
   *  renders `GET /products/{id}/cover-image` on this and never on the column,
   *  which is null for every product whose cover is the implicit default. */
  has_cover: boolean;
  parts_count: number;
  plates_count: number;
  lines_count: number | null;
  /** Whole units the free stock can already make (pass 8) — `min` over the
   *  counted parts of `balance / qty_per_unit`, floored. Carried by the LIST
   *  response at no extra request, so the card reads it directly. */
  kits_available: number | null;
  /** Free ready units over every finished-goods position of the product. */
  finished_available: number | null;
  /** The product's plate materials, colours and printer models (stored facets) — a
   *  model only from a printable file (WS-13 E1 K2). */
  materials: string[];
  colors: string[];
  models: string[];
  /** WS-13 E1 PC2 — a linked file outside the trash can be printed as it is. */
  sliced: boolean;
  /** PC3 — printed parts that are parts (a zero in the kit counts, «not counted» does not). */
  printed_parts_count: number;
  purchased_parts_count: number;
  /** The variant groups' names, in their order. */
  variant_group_names: string[];
  /** WS-13 E5 H01 — the groups with their options, in order; a `null` standard means
   *  the group has no standard option and the server leaves it unchosen. The detail
   *  (`Product`) carries the full groups under the same name. */
  variant_groups: ListVariantGroup[];
  /** Distinct active orders with a line of the product. */
  active_orders_count: number | null;
  /** Ready-goods positions on record, and those below their minimum. */
  finished_positions: number | null;
  finished_below_min: number | null;
}

export interface Product extends ProductListItem {
  /** A new file version changed the parts or left a plate unpaired, until the operator clears it. */
  version_notice?: VersionNotice | null;
  /** The sum of the product's files' waiting jobs still on a previous version. */
  version_lag?: VersionLag | null;
  description: string | null;
  notes: string | null;
  designer: string | null;
  license: string | null;
  source_url: string | null;
  design_id: string | null;
  attachments: ProductAttachment[];
  parts: ProductPart[];
  variant_groups: VariantGroup[];
  /** WS-13 E1 VR4 — the revision a variants draft is applied against. */
  variants_revision: string;
  /** The SKUs of combinations (spec workshop-variant-skus); the product's own SKU is `sku`.
   *  Ordered by the size of the set, then the SKU. */
  skus?: ProductSku[];
  library_file_ids: number[];
  library_folder_ids: number[];
  /** Units made for orders — every order status, the usable units attributed
   *  to each line, NOT capped at the line's need (an order that printed 3 of an
   *  ordered 2 reports 3, exactly as its order page does — see
   *  `order_metrics.units_delivered`). Still not "units ever printed": a print
   *  nobody ordered is not in it. */
  units_printed_total: number | null;
  /** WS-13 E9 A01 — attachments outside the gallery (not `pictures`). */
  documents_count: number;
  /** WS-13 E9 A01 — DISTINCT orders with a line of this product, any status. */
  orders_count: number | null;
  created_at: string;
  updated_at: string;
}

// ---------------------------------------------------------------------------
// Free stock of product parts (projects redesign, pass 8)
//
// Mirrors `backend/app/schemas/product.py` (`StockBalanceOut`,
// `StockMovementOut`, `ProductStockOut`, `StockAdjustIn`) and
// `schemas/project.py` (`StockMovedOut`, `BankSurplusResponse`) one field per
// field. Stock is a LEDGER of movements, never a counter — every number below
// is a sum the server computed, and nothing here adds anything up.
// ---------------------------------------------------------------------------

/**
 * Why a movement was written — the closed set of
 * `backend/app/services/part_stock.py::REASONS`, copied for the same reason
 * `STOCK_NOTE_TOKENS` is. Each maps to a `stock.reason.*` label in both
 * locales; an unknown reason is shown as its own token rather than a blank,
 * because a row with no reason at all is worse than an untranslated one.
 */
export const STOCK_REASONS = [
  'surplus_banked',
  'unfiled_print',
  'reserved_for_order',
  'reserved_parts_for_order',
  'reservation_released',
  'manual',
  'assembled',
  // spec workshop-order-issue, rule 6: what belongs to an order, in zero-sum pairs.
  'made_for_order',
  'held_for_order',
  'hold_released',
  'issued_for_order',
  // spec workshop-order-issue-followups, rule 45: broken while held, paired with hold_released.
  'written_off_for_order',
  // spec workshop-write-offs-and-manual-issue: free parts under an act, loose parts under a manual issue.
  'written_off',
  'issued',
] as const;

export type StockReason = (typeof STOCK_REASONS)[number];

/**
 * The finished-goods movement kinds — the closed set of
 * `backend/app/models/finished_stock.py::MOVEMENT_KINDS`, each with a
 * `stock.journal.kind.*` label in both locales.
 */
export const STOCK_ITEM_KINDS = [
  'receipt',
  'stocktake',
  'assembled',
  'produced',
  'reserve',
  'release',
  'issue',
  'written_off',
] as const;

/**
 * Every `note` the BACKEND writes — a closed set of tokens, never a sentence.
 *
 * ⚠️ **Source of truth: `backend/app/services/part_stock.py::NOTE_TOKENS`.**
 * Copied rather than derived because nothing on this side can import Python;
 * the copy is pinned by `ProductStock.test.tsx`, which also checks that each
 * token has a `stock.note.*` label in both locales. A movement whose note is
 * NOT one of these is the operator's own words and is shown verbatim — that is
 * the whole reason the backend's half is tokens (Ruling 17): a sentence written
 * once in English is read in the operator's language for the life of the
 * ledger, and cannot be translated after the fact.
 */
export const STOCK_NOTE_TOKENS = [
  'order_cancelled',
  'line_deleted',
  'project_deleted',
  'reservation_rewritten',
  'filed_under_order',
  'unfiled_from_order',
  'counted_by_operator',
  'defects_recorded',
  'assembled',
  'order_completed',
  'status_edited',
] as const;

export type StockNoteToken = (typeof STOCK_NOTE_TOKENS)[number];

/** A part's own count beside one of its options: «1200 – 8» (spec drukarmy-orders, §3). */
export interface OwnCount {
  option: string;
  qty: number;
}

/** One counted part and what is on its shelf. `qty_per_unit` rides along
 *  because the page's question is "how many kits", which is
 *  `balance / qty_per_unit` per part. */
export interface StockBalance {
  part_id: number;
  name: string;
  /** 0 = out of the kit: the part has a shelf but makes no kit (spec
   *  workshop-order-issue-followups, rule 34). */
  qty_per_unit: number;
  balance: number;
  /** Held by orders' parts lines — neither free nor reserved (followups, rule 49).
   *  Sent by `GET /products/{id}/stock`; the stock tab's rows leave it null. */
  held_for_orders?: number | null;
  /** WS-13 E1 ST4 — the groups the part is bound in and its options there, in the groups'
   *  order; `[]` (or absent) for a part in every configuration. */
  variants?: ProductPartVariant[];
  /** The part's own counts beside its options, in the group's order; `qty_per_unit` is the
   *  general count, for every option without one. */
  own_counts?: OwnCount[];
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** WS-13 E1 ST4 / Q12 — the kits the free shelf makes with ONE option of one group,
 *  every other group at its standard. */
export interface KitsByOption {
  group_id: number;
  group_name: string;
  option_id: number;
  option_name: string;
  is_default: boolean;
  kits: number;
}

/**
 * One row of the ledger.
 *
 * ⚠️ **`part_name` is the name, and a lookup in `balances` is not.** A part
 * that stopped counting keeps its history but leaves `balances`, so its
 * movements name a `part_id` no balance carries.
 *
 * `note` is a TOKEN from the backend's closed set for everything the server
 * wrote (translated through `stock.note.*`) and the operator's own words for a
 * hand correction (shown verbatim) — see `STOCK_NOTE_TOKENS`.
 */
export interface StockMovement {
  id: number;
  part_id: number;
  part_name: string;
  /** Signed: `+` onto the shelf, `−` off it. A reversal is a movement too. */
  delta: number;
  reason: string;
  project_line_id: number | null;
  /** Resolved server-side from the line — both null once the line is detached. */
  order_id: number | null;
  order_name: string | null;
  archive_id: number | null;
  note: string | null;
  created_by: number | null;
  created_at: string;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/**
 * How many movements `GET /products/{id}/stock` is asked for.
 *
 * Exported because the section has to SAY when it is showing a truncated
 * ledger: a full page of exactly this many rows is indistinguishable from a
 * complete history, and a product with two years of prints has plenty more.
 * One constant, read by the request and by the footer that reports it.
 */
export const STOCK_MOVEMENT_LIMIT = 200;

/** `GET /products/{id}/stock`. `balances` is counted parts only; `movements` is
 *  deliberately NOT filtered that way and comes newest first. */
export interface ProductStock {
  balances: StockBalance[];
  kits_available: number;
  /** WS-13 E1 ST5 — the stock page's own helper, for this product. */
  kits_by_option: KitsByOption[];
  movements: StockMovement[];
}

/** `POST /products/{id}/stock/adjust` — the operator's hand correction. The
 *  note is REQUIRED: a movement whose reason is `manual` says nothing at all
 *  unless the person making it does. */
export interface StockAdjust {
  part_id: number;
  /** Never zero — the server refuses one (422). */
  delta: number;
  note: string;
}

/** One part's change of stock, as the operator is told about it. */
export interface StockMoved {
  part_id: number;
  name: string;
  delta: number;
}

/** `GET /stock` — one product's row on the Stock tab. */
export interface StockReservation {
  line_id: number;
  order_id: number;
  /** `OR-0042` (WS-13 E1 ST4). */
  order_code: string;
  order_name: string;
  /** Always > 0 — a line holding nothing is not listed. */
  kits: number;
}

export interface StockProduct {
  id: number;
  name: string;
  /** The catalog flag — the tab MARKS a hidden product, never hides it. */
  is_active: boolean;
  origin: string;
  kits_available: number;
  /** Counted parts only, in the product's own part order. */
  parts: StockBalance[];
  /** Lines of ACTIVE orders holding kits; kits desc, then order name. */
  reservations: StockReservation[];
  /** WS-13 E1 ST4. */
  sku: string | null;
  /** Σ the counted parts' balances — what lies on the shelf, kits or not; the `shelf` sort key. */
  parts_on_shelf: number;
  /** Read for a page's rows only; the flat answer leaves it empty. */
  kits_by_option: KitsByOption[];
}

/** A row of the paged shelf list: the flat row plus its reservations' sum, counted by the server. */
export interface StockListItem extends StockProduct {
  reserved_kits: number;
}

export interface StockListPage {
  items: StockListItem[];
  meta: PaginationMeta;
}

export interface StockListParams extends PagedListParams {
  /** Server default is true; send `false` to include empty shelves. */
  with_stock?: boolean;
}

/** `GET /stock/figures` — the whole shelf, never the list's filters. */
export interface StockFigures {
  kits: number;
  kit_products: number;
  parts: number;
  reserved_kits: number;
  incomplete: number;
}

/** Rows per journal page — the request's `limit` and the hook's page size. */
export const STOCK_JOURNAL_PAGE = 50;

// ---- add to order (spec workshop-add-to-order) ----

/** One line the add-to-order dialog asks about — `line_id` names an existing
 *  line whose own reservation counts as free for it («pick from stock»). */
export interface StockSuggestItem {
  product_id: number;
  options?: number[];
  part_counts?: Record<number, number>;
  quantity: number;
  line_id?: number;
}

/** The server's proposal for a line: ready units of ITS configuration first,
 *  then kits of free parts, the rest to print. */
export interface StockSuggestion {
  product_id: number;
  finished_free: number;
  kits_free: number;
  from_finished: number;
  from_kits: number;
  to_print: number;
  position_id: number | null;
  position_code: string | null;
}

/** The operator's own numbers — taken as far as the shelf goes, never refused. */
export interface BatchStock {
  from_finished: number;
  from_kits: number;
}

export type BatchLine =
  | {
      kind: 'product';
      product_id: number;
      quantity: number;
      choices?: Record<number, number>;
      part_counts?: Record<number, number>;
      material?: string | null;
      color?: string | null;
      note?: string | null;
      stock: 'auto' | BatchStock;
    }
  | {
      kind: 'parts';
      product_id: number;
      part_counts: Record<number, number>;
      material?: string | null;
      color?: string | null;
      note?: string | null;
    }
  | {
      kind: 'plate';
      library_file_id: number;
      plate_index: number;
      copies: number;
      /** Omitted — the server's proposal (`auto`), which asks `stock:move` (WS-13 E13 O06). */
      stock?: 'auto' | { from_finished: number; from_kits: number };
      material?: string | null;
      color?: string | null;
      note?: string | null;
    };

/** What a line asked of the shelf and what it got — less when the shelf moved. */
export interface LineIntake {
  line_id: number;
  asked_finished: number;
  got_finished: number;
  asked_kits: number;
  got_kits: number;
}

export interface BatchLinesResult {
  order: Order;
  results: LineIntake[];
}

// ---------- issuing an order in batches (spec workshop-order-issue) ----------

/** Who takes the goods — copied into the issue as text. */
export interface FulfilmentRecipient {
  name: string | null;
  phone: string | null;
  delivery_method: string | null;
  delivery_details: string | null;
  /** Keep the recipient as the customer's contact — `customers:update` (spec issue-recipient-as-contact). */
  save_as_contact?: boolean;
  /** The contact picked from the search — preferred among namesakes of the same person. */
  contact_id?: number | null;
}

/** `GET /customers/{id}/recipients` — a contact an issue may take its recipient from. */
export interface RecipientChoice {
  id: number;
  code: string;
  name: string | null;
  phone: string | null;
  delivery_method: string | null;
  delivery_details: string | null;
}

/** `GET /customers/{id}/contact-plan` — what keeping the recipient would do, decided by the server. */
export interface ContactPlan {
  action: 'create' | 'update_delivery' | 'none';
  contact_id: number | null;
  contact_name: string | null;
  has_contacts: boolean;
}

/** One part of a parts line in the issue dialog. */
export interface FulfilmentPartState {
  stock_qty?: number;
  part_id: number;
  name: string;
  wanted: number;
  can_receive: number;
  /** On the shelf under the order now. */
  held: number;
  issued: number;
  /** Written off under the order (spec workshop-order-issue-followups, rule 44). */
  written_off: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

/** What a line can assemble, receive and issue now — `order_fulfilment.state`, the
 *  same arithmetic the POST checks against. */
export interface FulfilmentLineState {
  line_id: number;
  product_id: number;
  product_name: string;
  mode: LineMode;
  ordered: number;
  from_finished: number;
  kits_reserved: number;
  can_assemble: number;
  can_receive: number;
  /** Printed beyond the line's quantity: so many more units could be received were it raised by them. */
  over: number;
  held: number;
  issued: number;
  /** Written off under the order — a parts line sums its parts'. */
  written_off: number;
  parts: FulfilmentPartState[];
  /** WS-13 E6 H04 — the line's configuration with names; tells two lines of one product apart. */
  configuration: LineConfiguration | null;
  /** WS-13 E6 H04 — where the line's configuration is kept; null for a parts line or none yet. */
  stock_position: { id: number; code: string; location: string | null } | null;
}

/** `GET /projects/{id}/fulfilment`. */
export interface FulfilmentState {
  lines: FulfilmentLineState[];
  ordered: number;
  issued: number;
  held: number;
  fully_issued: boolean;
  /** What a batch could assemble, receive and issue now, over the whole order — the
   *  banner's numbers, never summed here. */
  can_assemble: number;
  can_receive: number;
  can_issue: number;
  /** No customer: the order issues nothing and closes to stock once everything is received
   *  (spec workshop-order-issue-followups, rules 35–36). */
  closes_to_stock: boolean;
  /** What completing asks, answered by the server — never derived here. */
  can_complete: boolean;
  /** The order's contact, else the customer's main contact. */
  recipient: FulfilmentRecipient;
  /** The order's customer — whose contacts the dialog searches. */
  customer_id?: number | null;
  /** The order's newest documents, with what the dialog says about them. */
  seen: FulfilmentDocuments & {
    issue_code: string | null;
    issue_units: number | null;
    write_off_code: string | null;
  };
}

/** The newest dispatch note and write-off act of an order; 0 for none. */
export interface FulfilmentDocuments {
  issue_id: number;
  write_off_id: number;
}

export interface FulfilmentPartBody {
  part_id: number;
  receive: number;
  issue: number;
  write_off?: number;
}

export interface FulfilmentLineBody {
  line_id: number;
  assemble?: number;
  receive?: number;
  issue?: number;
  write_off?: number;
  parts?: FulfilmentPartBody[];
}

export interface BoxSize {
  name: string;
  length_mm: number;
  width_mm: number;
  height_mm: number;
  tare_g: number;
}

export type ShippingBox = BoxSize | (Omit<BoxSize, 'name'> & { preset: 'np'; kg: number });

export interface BoxGroup extends BoxSize {
  count: number;
  gross_g: number;
  units: number | null;
  remember?: boolean;
}

export interface FulfilmentBody {
  packing?: { groups: BoxGroup[] };
  lines: FulfilmentLineBody[];
  recipient: FulfilmentRecipient;
  waybill: string | null;
  note: string | null;
  complete: boolean;
  /** Why the batch writes something off — required when it does (followups, rule 46). */
  write_off_note: string | null;
  /** What the dialog was opened over: a newer document refuses the batch (409
   *  `order_document_since`), so a press whose answer was lost hands nothing over again. */
  seen: FulfilmentDocuments;
  /** The order was made of a DrukArmy request: tell it of this dispatch note. */
  report?: DrukArmyReportBody;
  /** Or: the parcel is reported on DrukArmy's site already – that report. */
  report_there?: number;
}

export interface FulfilmentResult {
  order: Order;
  /** The issue this batch opened; null when it issued nothing. */
  issue_id: number | null;
  /** Its dispatch note, `DN-0042`. */
  issue_code: string | null;
  /** WS-13 E6 H03 — the units the sealed note carries; null without an issue. */
  issue_units: number | null;
  /** The write-off act this batch opened, `WO-0007`; null when it wrote nothing off. */
  write_off_id?: number | null;
  write_off_code?: string | null;
  /** The note's report to DrukArmy, on its way now; null – it is not told of this note. */
  report_id?: number | null;
}

/** `GET /projects/{id}/stock-offers` — what the shelves could give for what nobody
 *  printed, is printing or queued. */
export interface StockOffer {
  line_id: number;
  product_name: string;
  from_finished: number;
  kits: number;
  parts?: Record<number, number>;
}

/** `POST /projects/{id}/take-stock` — what the banner SHOWED per line; omitted, the
 *  current offers. The answer says what each line asked and got. */
export interface TakeStockBody {
  lines?: { line_id: number; from_finished: number; kits: number; parts?: Record<number, number> }[];
}

export interface TakeStockResult {
  order: Order;
  results: (LineIntake & { asked_parts?: Record<number, number>; got_parts?: Record<number, number> })[];
}

/** One line of «what was issued» in a list row. */
export interface StockIssueSummaryLine {
  product_name: string;
  part_name: string | null;
  quantity: number;
  /** The product row's configuration from the line's snapshot — the same the document names
   *  (WS-13 E12 A01); null for a part's row. */
  configuration: LineConfiguration | null;
}

/** One issue = one dispatch note (spec workshop-dispatch-notes, rule 12) — its snapshot. */
export interface StockIssueRow {
  id: number;
  /** `DN-0042` — never built here. */
  code: string;
  created_at: string;
  /** null — a manual issue, or the order was deleted (`order_code` still says the basis). */
  project_id: number | null;
  order_code: string | null;
  order_name: string | null;
  /** The order's external ID as the note recorded it (m285); always sent — optional only for older fixtures. */
  order_external_id?: string | null;
  customer_id: number | null;
  customer_name: string;
  units: number;
  lines_count: number;
  summary: StockIssueSummaryLine[];
  recipient_name: string | null;
  recipient_phone: string | null;
  delivery_method: string | null;
  delivery_details: string | null;
  waybill: string | null;
  note: string | null;
  created_by_name: string | null;
  /** The recipient and the note are left out — the caller neither keeps the contacts nor ships
   *  the goods (WS-13 E13 O25); the document does not open for them. */
  restricted?: boolean;
}

/** A product as a stock dialog picks it (`GET /stock/catalog`, WS-13 E13 STK-10): its options and
 *  its origin — no prices, no part shelf, no order counts, so a storekeeper needs no catalog read. */
export interface StockCatalogProduct {
  id: number;
  code: string;
  name: string;
  sku: string | null;
  /** The SKUs of its combinations; `sku` is the product's own. */
  combination_skus?: string[];
  origin: ProductOrigin;
  is_active: boolean;
  has_cover: boolean;
  variant_groups: { id: number; name: string; default_option_id: number | null; options: { id: number; name: string }[] }[];
}

/** A customer as a picker names it (`GET /customers/options`, WS-13 E13 R12) — no contacts. */
export interface CustomerOption {
  id: number;
  code: string;
  name: string;
}

/** A contact as the order form picks one (`GET /customers/{id}/contact-options`) — name and role. */
export interface ContactOption {
  id: number;
  code: string;
  name: string | null;
  role: string | null;
}

export interface StockIssuePage {
  items: StockIssueRow[];
  meta: PaginationMeta;
}

export interface DispatchNoteSupplier {
  name: string;
  address: string;
  phone: string;
  code: string;
  iban: string;
}

export interface DispatchNoteLine {
  position: number;
  /** null — the product was deleted; the text stays. */
  product_id: number | null;
  product_name: string;
  sku: string | null;
  configuration: LineConfiguration;
  /** A parts line's part; null for a product's row. */
  part_name: string | null;
  quantity: number;
}

/** `GET /stock-issues/{id}` — the document, drawn only from its snapshot. */
export interface DispatchNote extends StockIssueRow {
  packing?: { groups: BoxGroup[] };
  supplier: DispatchNoteSupplier;
  lines: DispatchNoteLine[];
}

/** `GET /stock-issues/` — every filter, the search and the sort run on the server. */
export interface DispatchNotesParams {
  q?: string;
  customer_id?: number;
  project_id?: number;
  sort_by?: string;
  page: number;
  per_page?: number;
  all?: boolean;
}

/** One row of a write-off or a manual issue: a position or a part, how many, and what the
 *  dialog saw — free units, or for `from_reserve` the reserve held without an order. */
export interface StockBatchLine {
  item_id?: number;
  part_id?: number;
  qty: number;
  expected: number;
  from_reserve?: boolean;
}

/** A row the server found changed since the dialog read it (`stock_changed`): a Workshop stock
 *  item or product part, or a spare part counted at an inventory. */
export interface StockChangedRow {
  kind: 'item' | 'part' | 'spare_part';
  id: number;
  /** A position's «from reserve» row — told apart from its free row. */
  from_reserve: boolean;
  expected: number;
  current: number;
}

/** `POST /stock/write-offs` — one reason for the act, and its rows. */
export interface WriteOffBody {
  note: string;
  lines: StockBatchLine[];
}

export interface WriteOffCreated {
  id: number;
  /** `WO-0007` — never built here. */
  code: string;
  units: number;
}

/** `POST /stock-issues/` — several rows to a customer, one dispatch note. */
export interface ManualIssueBody {
  customer_id: number;
  recipient?: FulfilmentRecipient;
  waybill?: string | null;
  note?: string | null;
  lines: StockBatchLine[];
}

export interface ManualIssueCreated {
  issue_id: number;
  issue_code: string;
  units: number;
}

/** A write-off act in a list — from its snapshot. */
export interface WriteOffRow {
  id: number;
  /** `WO-0007` — never built here. */
  code: string;
  created_at: string;
  note: string;
  units: number;
  lines_count: number;
  summary: StockIssueSummaryLine[];
  created_by_name: string | null;
  /** An order's write-off; the code and name stay after the order is deleted. */
  project_id: number | null;
  order_code: string | null;
  order_name: string | null;
  /** The order's external ID as the act recorded it (m285); always sent — optional only for older fixtures. */
  order_external_id?: string | null;
}

export interface WriteOffPage {
  items: WriteOffRow[];
  meta: PaginationMeta;
}

/** `GET /stock/write-offs/{id}` — the act, drawn only from its snapshot. */
export interface WriteOff extends WriteOffRow {
  supplier: DispatchNoteSupplier;
  lines: DispatchNoteLine[];
}

export interface WriteOffsParams {
  q?: string;
  project_id?: number;
  sort_by?: string;
  page: number;
  per_page?: number;
  all?: boolean;
}

export type StockPickPurpose = 'write_off' | 'issue';

/** A position or a counted part the dialogs may pick. */
export interface PickableRow {
  kind: 'item' | 'part';
  id: number;
  /** `SK-0012` for a position; the part's name for a part. */
  label: string;
  configuration: LineConfiguration | null;
  /** A position's SKU by its configuration; a part's is the product's own. */
  sku?: string | null;
  free: number;
  /** A position's reserve held without an order — offered «from reserve» in an issue. */
  manual_reserved: number;
}

export interface PickableProduct {
  product_id: number;
  product_name: string;
  sku: string | null;
  rows: PickableRow[];
}

export interface PickablePage {
  items: PickableProduct[];
  meta: PaginationMeta;
}

/** `PATCH /stock-issues/{id}` — the waybill (at most 24 characters) and the note. */
export interface StockIssueUpdate {
  waybill?: string | null;
  note?: string | null;
}

/** The most a waybill number may be — `models/stock_issue.py::WAYBILL_MAX`. */
export const WAYBILL_MAX = 24;

/** A printed part of a catalogue product — the dialog's «parts of a product» tab. */
export interface ProductPartRow extends PartSourcesSummary {
  part_id: number;
  name: string;
  /** The groups the part is bound in and its options there; `[]` — every configuration. */
  variants: ProductPartVariant[];
  product: { id: number; code: string; name: string; sku: string | null };
  /** WS-13 E1 K3 — the models THIS part's sliced sources are sliced for. */
  models: string[];
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

export interface ProductPartsPage {
  items: ProductPartRow[];
  meta: PaginationMeta;
}

export interface ProductPartsParams extends PagedListParams {
  /** A printer model, or `none` — nothing of the product is sliced (WS-13 E1 PS4). */
  model?: string;
}

// ---- finished goods (spec workshop-finished-goods, rules 16–22) ----

/** The list's modes: on record (any stock, reservation or minimum), under the minimum, reserved, every position. */
export type StockItemsMode = 'tracked' | 'low' | 'reserved' | 'all';

export interface StockProductRef {
  id: number;
  name: string;
  sku: string | null;
  has_cover: boolean;
}

/**
 * One finished-goods position — a product in one configuration. Every figure
 * is the server's: `available` is `on_hand − reserved`, `below_min` its
 * comparison with the minimum, `can_assemble` the kits the free-parts shelf
 * holds for exactly this configuration.
 */
export interface StockItem {
  id: number;
  /** `SK-0003` — derived from the id on the server, never built here. */
  code: string;
  product: StockProductRef;
  /** The same shape as an order line's — `lineConfigLabel` captions both. */
  configuration: LineConfiguration;
  /** This configuration's SKU — a combination's when one matches, else the product's
   *  (resolved on the server; `product.sku` stays the product's own). */
  sku?: string | null;
  /** Null — «not assigned». */
  location: string | null;
  on_hand: number;
  reserved: number;
  available: number;
  min_qty: number;
  below_min: boolean;
  /** How many the free quantity is short of the minimum — 0 when not below it. */
  short_by: number;
  can_assemble: number;
}

/** `POST /stock/moves` — the position after it; `moved` false when nothing moved
 *  (a count that matched the shelf). */
export interface StockMoveResult extends StockItem {
  moved: boolean;
  /** An issue's dispatch note (spec workshop-dispatch-notes, rule 17). */
  issue_id?: number | null;
  issue_code?: string | null;
}

export interface StockItemsPage {
  items: StockItem[];
  meta: PaginationMeta;
}

export interface StockItemsParams extends PagedListParams {
  mode?: StockItemsMode;
  product_id?: number;
}

/** `GET /stock/items/summary` — the whole farm, never the list's filters. */
export interface StockItemsSummary {
  on_hand: number;
  reserved: number;
  available: number;
  tracked: number;
  below_min: number;
}

/** A reservation group; `project_line_id` null — held without an order. */
export interface StockReservationGroup {
  project_line_id: number | null;
  project_id: number | null;
  project_code: string | null;
  /** The order's name (WS-13 E12 F6): «OR-… · name — N pcs». */
  project_name: string | null;
  qty: number;
}

export interface StockItemSibling {
  id: number;
  code: string;
  configuration: LineConfiguration;
  on_hand: number;
  available: number;
}

/** A part of the position's kit: how many one unit takes and how many the free shelf holds. */
export interface StockItemPart {
  part_id: number;
  name: string;
  per: number;
  on_shelf: number;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

export interface StockItemDetail extends StockItem {
  reservations: StockReservationGroup[];
  siblings: StockItemSibling[];
  parts: StockItemPart[];
}

/** What a dialog shows for a product and its options before anything moves. */
export interface StockLookup {
  /** Null — this configuration has no position yet. */
  item: StockItem | null;
  configuration: LineConfiguration;
  can_assemble: number;
  /** The configuration's printed parts — per unit and on the free shelf. */
  parts: StockItemPart[];
}

export type StockMoveKind = 'receipt' | 'stocktake' | 'reserve' | 'release' | 'issue';

/** The most one request may move or set — `schemas/finished_stock.py::MAX_QTY`. */
export const STOCK_MAX_QTY = 1_000_000;

/** `POST /stock/moves` — a position by id, or a product and its chosen options. */
export interface StockMoveBody {
  kind: StockMoveKind;
  item_id?: number;
  product_id?: number;
  options?: number[];
  qty?: number;
  /** Інвентаризація — the counted quantity; the movement is the difference. */
  counted?: number;
  note?: string;
  customer_id?: number;
  from_reserve?: boolean;
  /** An issue: the waybill, and who takes the goods (absent — the customer's main contact). */
  waybill?: string | null;
  recipient?: FulfilmentRecipient;
}

export interface StockAssembleBody {
  item_id?: number;
  product_id?: number;
  options?: number[];
  qty: number;
  note?: string;
}

export interface StockItemParamsBody {
  location?: string | null;
  min_qty?: number;
}

export type StockJournalBook = 'both' | 'finished' | 'parts';

/**
 * One movement of either ledger. A finished row carries `delta_on_hand` /
 * `delta_reserved` and `item`; a parts row carries `delta` and `part_name`
 * (and `item` when the parts went into a position). `note` is a token for what
 * the server wrote and the operator's words otherwise, as on the parts ledger.
 */
export interface StockJournalRow {
  book: 'finished' | 'parts';
  id: number;
  created_at: string;
  product_id: number | null;
  product_name: string | null;
  item: { id: number; code: string; configuration: LineConfiguration } | null;
  part_name: string | null;
  kind: string;
  delta: number;
  delta_on_hand: number;
  delta_reserved: number;
  note: string | null;
  customer: { id: number; name: string } | null;
  project: { id: number; code: string; name: string | null } | null;
  /** The dispatch note of an issue movement. */
  issue?: { id: number; code: string } | null;
  /** The write-off act a write-off belongs to. */
  write_off?: { id: number; code: string } | null;
  user: { id: number; username: string } | null;
  /** A parts-book row's part (part thumbnails E4, D1). */
  part_id?: number | null;
  /** The part's picture (spec part-thumbnails §11.3); always sent, optional until a surface reads it. */
  image?: PartImageRef | null;
}

export interface StockJournalPage {
  items: StockJournalRow[];
  /** Set only when the page came back full — a short page is the end. */
  next_cursor: string | null;
  /** WS-13 E1 ST1 — set in the numbered-page mode, null in the cursor mode. */
  meta: PaginationMeta | null;
}

export interface StockJournalParams {
  book?: StockJournalBook;
  product_id?: number;
  item_id?: number;
  kind?: string;
  cursor?: string | null;
  limit?: number;
  /** WS-13 E1 ST1 — numbered pages instead of the cursor; never both. */
  page?: number;
  per_page?: number;
  sort_by?: 'date-desc' | 'date-asc';
}

/** `GET /stock/journal/products` — a product the chosen books moved (WS-13 E1 ST2). */
export interface StockJournalProduct {
  id: number;
  code: string;
  name: string;
}

/** `POST /projects/{id}/bank-surplus`. `nothing_to_bank` is not "`moved` is
 *  empty" restated — it is the answer to a second press, which is a success. */
export interface BankSurplusResponse {
  moved: StockMoved[];
  nothing_to_bank: boolean;
}

/** One member of an `Auxiliaries/` folder inside a 3MF. `url` is built by the
 *  server, which decides whether the picture route or the download route can
 *  serve it — that split is a server rule, not one to re-derive here. */
export interface CardAux {
  name: string;
  zip_path: string;
  size: number;
  url: string;
}

/** What a 3MF says about itself. `error` set means the file could not be read;
 *  the card screen degrades and the request still succeeded. */
export interface CardData {
  title: string | null;
  description: string | null;
  designer: string | null;
  designer_user_id: string | null;
  license: string | null;
  copyright: string | null;
  creation_date: string | null;
  modification_date: string | null;
  origin: string | null;
  profile_title: string | null;
  profile_description: string | null;
  profile_cover: string | null;
  profile_user_id: string | null;
  profile_user_name: string | null;
  design_model_id: string | null;
  design_profile_id: string | null;
  design_region: string | null;
  auxiliaries: Record<string, CardAux[]>;
  error: string | null;
}

/**
 * What a card fill did, or refused to do — a CODE plus params, never prose.
 *
 * ⚠️ The phrasing lives in `products.card.notes.*` in BOTH locales, because the
 * server has no idea which language the operator reads. A new code on the wire
 * with no key here renders as its own key; that is the trade for never
 * shipping an untranslatable English sentence out of the backend.
 */
export interface CardNote {
  code:
    | 'file_missing'
    | 'unreadable'
    | 'filled_field'
    | 'replaced_files'
    | 'imported_files'
    | 'skipped_extension'
    | 'skipped_too_large'
    | 'skipped_unreadable'
    | 'skipped_unsaved'
    | 'nothing_to_fill'
    // Import-only. Everything a ZIP claimed that this farm could not take.
    | 'import_file_missing'
    | 'import_file_refused'
    | 'import_part_duplicate_key'
    | 'import_plate_missing'
    | 'import_bad_category'
    | 'import_attachment_missing'
    | 'import_bad_name'
    | 'import_cover_missing';
  params: Record<string, string | number>;
}

export interface RereadResponse {
  product: Product;
  notes: CardNote[];
}

/** `POST /products/from-file/{id}` (WS-13 E10 A02) — the new product and what its file gave. */
export interface ProductFromFileResponse {
  product: Product;
  notes: CardNote[];
}

/** `POST /products/import`. ⚠️ `warnings` are `CardNote` CODES like every other
 *  card answer — the phrasing lives in `products.card.notes.*`, in both
 *  locales, because the server has no idea which language the operator reads. */
export interface ProductImportResponse {
  product: Product;
  warnings: CardNote[];
}

export interface ProductCreate {
  name: string;
  description?: string | null;
  notes?: string | null;
  designer?: string | null;
  license?: string | null;
  source_url?: string | null;
  design_id?: string | null;
  /** A blank SKU / version is stored as none; the SKU is unique without case (409). */
  sku?: string | null;
  version?: string | null;
  category_id?: number | null;
  /** `ready` is refused (409) until the product has parts and a plate. */
  status?: ProductStatus;
}

/** `Partial<ProductCreate>` rather than `extends ProductCreate`: an interface
 *  may not relax a required member of the one it extends, and every field is
 *  optional on a PATCH. */
export interface ProductUpdate extends Partial<ProductCreate> {
  is_active?: boolean;
  origin?: 'catalog';
}

export interface ProductListParams {
  /** Unset = both; `false` is a real filter, so it is sent as `active=false`. */
  active?: boolean;
  q?: string;
  include_adhoc?: boolean;
}

/** The catalog page's filters (spec workshop-product-catalog, rule 9) — each a request parameter. */
export interface ProductCatalogFilters {
  /** A category id, or `none` for the uncategorized. */
  category?: string;
  material?: string;
  color?: string;
  model?: string;
  status?: ProductStatus;
  /** The old name of `stock: 'kits'`; the server refuses both together. */
  in_stock?: boolean;
  /** WS-13 E1 PC1 — ready units free, a free kit, or a position below its minimum. */
  stock?: 'finished' | 'kits' | 'below_min';
  /** WS-13 E1 PC2 — a printable file is (or is not) linked. */
  sliced?: boolean;
}

// API Key types
export interface APIKey {
  id: number;
  name: string;
  key_prefix: string;
  user_id: number | null;
  can_queue: boolean;
  can_control_printer: boolean;
  can_read_status: boolean;
  can_access_cloud: boolean;
  can_access_mcp?: boolean;
  can_read_mcp_logs?: boolean;
  /** Personal data over MCP (m283) — on top of the owner's screen right. */
  can_read_mcp_personal?: boolean;
  /** Camera pictures over MCP (m324) — on top of the owner's camera right. */
  can_read_mcp_camera?: boolean;
  /** Narrowly-scoped opt-in for POST /settings/electricity-price so HA
   *  dynamic-tariff integrations can update energy_cost_per_kwh. Does NOT
   *  grant general SETTINGS_UPDATE. Default false. */
  can_update_energy_cost: boolean;
  /** Send messages to the farm as an external app (POST /notifications/external-message). Default false. */
  can_send_notifications: boolean;
  /** File-manager scope: library upload/rename/delete-own + MakerWorld import.
   *  GHSA-r2qv-8222-hqg3. Default true (mirrors can_queue). */
  can_manage_library: boolean;
  /** Inventory write scope: spool/catalog/forecast writes. Default true. */
  can_manage_inventory: boolean;
  /** Maintenance write scope: log/reset maintenance, edit intervals, type catalog (#1832 follow-up). */
  can_manage_maintenance: boolean;
  /** Archive write scope: create/update/delete print archives — not purge (#1888). */
  can_manage_archives: boolean;
  /** Project write scope: create/update/delete projects + add archives (#1893). */
  can_manage_projects: boolean;
  can_print_labels: boolean;
  printer_ids: number[] | null;
  enabled: boolean;
  last_used: string | null;
  created_at: string;
  expires_at: string | null;
  contract_version?: number;
  retired_at?: string | null;
  retired_reason?: string | null;
}

export interface CredentialRolloutStatus {
  contract_key: string;
  episode_id: string | null;
  ownerless_api_key_count: number;
  owned_api_key_count: number;
  long_lived_token_count: number;
  /** Retired keys and tokens still listed: the notice stays until none is left to reissue. */
  outstanding_api_key_count: number;
  outstanding_long_lived_token_count: number;
  created_at: string | null;
  delivered_at: string | null;
  notification_state: 'none' | 'pending' | 'delivered';
  runtime_phase: string;
}

export interface APIKeyCreate {
  name: string;
  can_queue?: boolean;
  can_control_printer?: boolean;
  can_read_status?: boolean;
  can_access_cloud?: boolean;
  can_access_mcp?: boolean;
  can_read_mcp_logs?: boolean;
  /** Personal data over MCP (m283) — on top of the owner's screen right. */
  can_read_mcp_personal?: boolean;
  /** Camera pictures over MCP (m324) — on top of the owner's camera right. */
  can_read_mcp_camera?: boolean;
  can_update_energy_cost?: boolean;
  can_send_notifications?: boolean;
  can_manage_library?: boolean;
  can_manage_inventory?: boolean;
  can_manage_maintenance?: boolean;
  can_manage_archives?: boolean;
  can_manage_projects?: boolean;
  can_print_labels?: boolean;
  printer_ids?: number[] | null;
  expires_at?: string | null;
}

export interface APIKeyCreateResponse extends APIKey {
  key: string;  // Full key, only shown on creation
}

export interface APIKeyUpdate {
  name?: string;
  can_queue?: boolean;
  can_control_printer?: boolean;
  can_read_status?: boolean;
  can_access_cloud?: boolean;
  can_access_mcp?: boolean;
  can_read_mcp_logs?: boolean;
  /** Personal data over MCP (m283) — on top of the owner's screen right. */
  can_read_mcp_personal?: boolean;
  /** Camera pictures over MCP (m324) — on top of the owner's camera right. */
  can_read_mcp_camera?: boolean;
  can_update_energy_cost?: boolean;
  can_send_notifications?: boolean;
  can_manage_library?: boolean;
  can_manage_inventory?: boolean;
  can_manage_maintenance?: boolean;
  can_manage_archives?: boolean;
  can_manage_projects?: boolean;
  can_print_labels?: boolean;
  printer_ids?: number[] | null;
  enabled?: boolean;
  expires_at?: string | null;
}

// Camera diagnostic result (#1395 follow-up). Returned by
// POST /printers/{id}/camera/diagnose; the frontend modal renders one
// row per stage and looks up the summary code in i18n for the user-
// facing remediation hint.
export interface CameraDiagnoseStage {
  name: 'tcp_reachable' | 'first_frame' | 'live_stream_active';
  status: 'ok' | 'failed' | 'skipped';
  duration_ms: number;
  code: string | null;
  /** Whether the successful first-frame test opened its own capture or joined one already in flight. */
  source?: 'fresh' | 'coalesced' | null;
}

export interface CameraDiagnoseResult {
  printer_id: number;
  protocol: 'rtsp' | 'chamber_image';
  port: number;
  // 'default' = historical X1/H2 tuning. Anything else = this model has
  // an override entry in backend/app/services/camera_profiles.py.
  profile: string;
  overall_status: 'ok' | 'failed';
  stages: CameraDiagnoseStage[];
  // i18n key under `camera.diagnose.summary.*`.
  summary_code: string;
  /** Descriptive Bambu Studio catalog metadata. It does not select a transport. */
  catalog_capabilities?: Record<string, unknown>;
}

export interface CameraStreamStatus {
  active: boolean;
  stalled: boolean;
  /** Whether the stream of the view that asked (by the id it sent) is still
   *  attached. `active` / `stalled` answer for the upstream every viewer
   *  shares. Absent when the read named no stream, or on an older server. */
  viewer_attached?: boolean | null;
  has_frames: boolean;
  seconds_since_frame: number | null;
  stream_uptime: number | null;
  source: 'rtsp' | 'chamber_image' | 'external' | null;
  subscribers: number;
}

// Connection diagnostic (GET /printers/{id}/diagnostic and
// POST /printers/diagnostic). Each check's `id` + `status` resolve a
// localized title/fix under `diagnostic.check.*`; `params` interpolate it.
export type DiagnosticStatus = 'pass' | 'fail' | 'warn' | 'skip';

export interface DiagnosticCheck {
  id:
    | 'port_mqtt'
    | 'port_ftps'
    | 'port_rtsps'
    // macOS only (upstream #3114): the Local Network permission.
    | 'macos_local_network'
    | 'network_mode'
    | 'subnet'
    | 'mqtt_auth'
    | 'developer_mode'
    // ⚠️ These two were emitted by ``services/printer_diagnostic.py`` for
    // months without being named here — the modal renders every check the
    // same way, so a missing member costs nothing at runtime and shows up
    // only when a test writes the id out. Grep that file when adding a check.
    | 'external_storage'
    | 'printer_publishing';
  status: DiagnosticStatus;
  params: Record<string, string | number>;
}

export interface PrinterDiagnosticResult {
  printer_id: number | null;
  ip_address: string;
  overall: 'ok' | 'warnings' | 'problems';
  checks: DiagnosticCheck[];
}

// --- Log-health scan: self-service triage on the System page + bug reporter.
// The backend matches recent logs against a curated known-issue catalog;
// human-readable cause/fix text is rendered from i18n keys keyed by signature_id.
export type LogFindingSeverity = 'error' | 'warning';
export type LogFindingCategory = 'layer8' | 'environment' | 'bug';

export interface LogFinding {
  signature_id: string;
  severity: LogFindingSeverity;
  category: LogFindingCategory;
  wiki_anchor: string;
  count: number;
  first_seen: string;
  last_seen: string;
  sample: string;
}

/** Why an archive was left without its 3MF (``extra_data.no_3mf_reason``, audit D6). */
export type No3MFReason = 'ftps_refused' | 'auth_rejected' | 'unreachable' | 'not_found';

export interface No3MFWarning {
  /** Some archive of the last 30 days was left without its 3MF. */
  has_fallback: boolean;
  /** The most urgent of ``reasons``. */
  reason: No3MFReason | null;
  /** Every reason among those archives, most urgent first; ``null`` (none recorded) last. */
  reasons: (No3MFReason | null)[];
}

export interface SystemHealthResult {
  findings: LogFinding[];
  scanned_entries: number;
  log_available: boolean;
  summary: {
    total: number;
    layer8: number;
    environment: number;
    bug: number;
  };
  /** The print-state observer's cached reading for the caller's printers; ``null`` without the read rights. */
  print_state?: PrintStateHealth | null;
}

/** One short mention of the print-state diagnostics: counts and codes, never a repair. */
export interface PrintStateHealth {
  by_code: Record<string, number>;
  /** Shown in Info, never counted here. */
  observations?: Record<string, number>;
  stall_tracking?: PrintStateStallTracking;
  printers: { printer_id: number; codes: string[] }[];
  checked_at: string | null;
  /** ``unavailable`` when the last background read failed -- never read as a healthy farm. */
  error: string | null;
  coverage: { cycle_complete: boolean; truncated: boolean; checked: number };
}

// Long-lived camera-stream tokens (#1108)
export interface LongLivedToken {
  token_identity?: string;
  id: number;
  user_id: number;
  name: string;
  scope: string;
  lookup_prefix: string;
  created_at: string | null;
  expires_at: string | null;
  last_used_at: string | null;
  // Plaintext is only returned on create — null on every subsequent listing.
  token: string | null;
  contract_version?: number;
  retired_at?: string | null;
  retired_reason?: string | null;
  revoked_at?: string | null;
}

export interface LongLivedTokenCreate {
  name: string;
  expires_in_days: number;
  scope?: string;
}

// Settings types
export type SecretAction = 'keep' | 'clear' | 'replace';

export interface AppSettings {
  ha_url_configured?: boolean;
  ha_url_opaque?: boolean;
  obico_ml_url_configured?: boolean;
  obico_ml_url_opaque?: boolean;
  ldap_server_url_configured?: boolean;
  ldap_server_url_opaque?: boolean;
  mqtt_password_configured?: boolean;
  ha_token_configured?: boolean;
  ldap_bind_password_configured?: boolean;
  obico_ml_token_configured?: boolean;
  octoeverywhere_api_key_configured?: boolean;
  prometheus_token_configured?: boolean;
  virtual_printer_access_code_configured?: boolean;
  /** Markdown the administrator shows at the top of the Connect slicer page (N37). */
  virtual_printer_connect_instructions?: string;
  mcp_enabled?: boolean;
  mcp_allow_http?: boolean;
  mcp_endpoint_url?: string;
  mcp_allowed_hosts?: string[];
  mcp_allowed_origins?: string[];
  save_thumbnails: boolean;
  capture_finish_photo: boolean;
  // Switch the chamber light on for the camera when it is off, and back off after
  camera_light_auto: boolean;
  // ...and also for Obico's frames, which run the whole print
  camera_light_auto_obico: boolean;
  /** Remove a recording from the printer once its archive has a copy. Opt-in. */
  delete_timelapse_after_attach: boolean;
  archive_3mf_retention_enabled: boolean;
  archive_3mf_retention_days: number;
  default_filament_cost: number;
  currency: string;
  /** Dispatch notes (spec workshop-dispatch-notes, rule 10) — copied into each new note. */
  document_supplier_name: string;
  document_supplier_address: string;
  document_supplier_phone: string;
  document_supplier_code: string;
  document_supplier_iban: string;
  energy_cost_per_kwh: number;
  // Where the price comes from. With 'homeassistant' the server reads the sensor hourly and
  // energy_cost_per_kwh is the last price read — never sent back by the settings page.
  energy_price_source?: 'fixed' | 'homeassistant';
  energy_price_ha_entity?: string;
  // Zigbee coordinator. Declared here as well as on the backend schema because
  // the settings PATCH is typed by this interface — an undeclared key would be
  // dropped on the way out, exactly as Pydantic drops one on the way in.
  zigbee_enabled: boolean;
  /** Direct-to-device label printing. Off unless somebody runs a bridge. */
  device_labels_enabled: boolean;
  /** A maintenance reset asks first and takes an optional comment (on by default). Off: it resets at once, no comment. */
  maintenance_confirm_reset: boolean;
  /** «Extended maintenance»: the downtime journal and the spare-parts catalog, a second level under Maintenance (off by default). */
  extended_maintenance_enabled: boolean;
  zigbee_transport: string;
  zigbee_path: string;
  check_updates: boolean;
  check_printer_firmware: boolean;
  include_beta_updates: boolean;
  // #1589: false hides the local username/password form on the login page;
  // BAMDUDE_LOCAL_LOGIN=true on the server flips the reported value back to
  // true so the env-var recovery path is visible to the SPA.
  local_login_enabled: boolean;
  telemetry_enabled: boolean;
  language: string;
  // Telegram
  telegram_registration_open: boolean;
  // AMS threshold settings
  ams_humidity_good: number;  // <= this is green
  ams_humidity_fair: number;  // <= this is orange, > is red
  ams_temp_good: number;      // <= this is green/blue
  ams_temp_fair: number;      // <= this is orange, > is red
  // The alarm's own threshold, separate from the display band (upstream
  // #2905). null = unset — the backend then alarms at ams_temp_fair.
  ams_temp_alarm?: number | null;
  ams_history_retention_days: number;  // days to keep AMS sensor history
  runout_zero_point_enabled: boolean;  // close a spool at exactly empty on an unambiguous runout
  runout_archive_spool_enabled: boolean;  // after the zero-point closes a spool, also archive it (closed episode only; off by default)
  ams_sync_bidirectional: boolean;     // debounced downward AMS corrections for Bambu-tagged spools
  runout_purge_grams: number;          // grams charged to the backup spool per AMS auto-switch (0 = off)
  usage_events_retention_hours: number; // hours to keep a finished print's usage-journal events
  printer_sensor_history_retention_days?: number;  // days to keep printer heater history
  plug_power_history_retention_days?: number;  // days to keep smart-plug power history
  sensor_history_retention_days?: number;  // days to keep sensor measurement history
  plug_power_sample_seconds?: number;  // how often plugs that never report are read
  log_retention_days: number;  // days to keep historical bamdude-YYYY-MM-DD.log archives
  slow_query_ms: number;  // log SQL statements slower than this (ms); 0 = off
  slow_request_ms: number;  // log HTTP requests slower than this (ms); 0 = off
  // Queue auto-drying settings
  queue_drying_enabled: boolean;  // Auto-dry AMS between queued prints
  queue_drying_block: boolean;  // Block queue until drying completes
  ambient_drying_enabled: boolean;  // Auto-dry idle printers based on humidity regardless of queue
  print_drying_enabled: boolean;  // Also auto-dry printers that are currently printing, on capable hardware (capped temp)
  auto_drying_sustained_minutes: number;  // Minutes humidity must stay above the threshold before an unscheduled auto-dry starts (0 = off)
  drying_presets: string;  // JSON blob of drying presets per filament type
  ams_humidity_thresholds: string;  // JSON blob of per-filament humidity thresholds (#1605)
  // Auto-queue routing
  queue_shortest_first: boolean;  // SJF + been_jumped guard for the auto-queue scheduler
  queue_loaded_filament_first: boolean;  // Printer queues: a job waiting for filament lets the jobs behind it run (upstream #3587)
  queue_max_wait_hours: number | null;  // ...until it has waited this long and its queue holds for it again; null = no limit
  queue_reread_unidentified_spools: boolean;  // Read the AMS spools loaded during a print before a queued job (upstream #3131)
  filament_override_inventory: boolean;  // AutoQueue's filament override offers the inventory's colours with their stock (upstream #3590)
  queue_group_batches: boolean;  // Queues: a batch's copies standing together are one group that moves whole (default on)
  auto_queue_rebalance_models: boolean;  // Move an order line's pending prints to idle printers of another model when that finishes sooner (spec 2026-09-10)
  auto_queue_compatible_models: boolean;
  auto_queue_return_failed: boolean;
  /** Which printer an AutoQueue job takes among printers equally fit for it (C01, upstream #2915). */
  model_dispatch_order?: ModelDispatchOrder;
  default_force_color_match: boolean;
  auto_order_for_batches: boolean;  // A multi-print batch from the print dialog proposes a new order when nothing open needs the plate
  prefer_lowest_filament: boolean;  // Drain the emptiest compatible spool first — honoured by AutoQueue AND by the Print dialog's auto-match
  // Preheat & heat-soak before queued prints (#1468)
  preheat_enabled: boolean;  // Master toggle / default for new queue items (false = dispatch immediately)
  preheat_filament_targets: string;  // JSON map of normalized filament type -> chamber target °C ('' = bundled defaults)
  preheat_max_wait_seconds: number;  // Cap on the chamber warm-up phase (60-3600)
  preheat_soak_seconds: number;  // Hold time at temperature after target reached / max-wait elapsed (0-1800)
  // Print modal settings
  per_printer_mapping_expanded: boolean;  // Whether custom mapping is expanded by default in print modal
  // Queue → By printer: the classic sections or the compact Conveyor rows
  queue_printer_view?: 'classic' | 'conveyor';
  // Customer order progress display
  order_progress_view?: 'classic' | 'stacked' | 'separate' | 'both';

  // Date/time format settings
  date_format: 'system' | 'us' | 'eu' | 'iso';
  time_format: 'system' | '12h' | '24h';
  // Filament tracking
  disable_filament_warnings: boolean;  // Disable filament warnings (print insufficiency and assignment mismatch)
  auto_add_unknown_rfid: boolean;  // When false, the backend skips auto-creating inventory spools for unknown RFID tags and instead broadcasts an unknown_tag event for the confirmation modal
  spool_display_template: string;  // Template for the synthesised spool display name (see utils/spoolName.ts)
  spool_sort_order: string;  // The operator's spool order, `field_asc,field_desc` levels (see utils/spoolSort.ts); '' = built-in
  // Default printer
  default_printer_id: number | null;
  // Dark mode theme settings
  dark_style: 'classic' | 'glow' | 'vibrant';
  dark_background: 'neutral' | 'warm' | 'cool' | 'oled' | 'slate' | 'forest';
  dark_accent: 'green' | 'teal' | 'blue' | 'orange' | 'purple' | 'red';
  // Light mode theme settings
  light_style: 'classic' | 'glow' | 'vibrant';
  light_background: 'neutral' | 'warm' | 'cool';
  light_accent: 'green' | 'teal' | 'blue' | 'orange' | 'purple' | 'red';
  // FTP retry settings
  ftp_retry_enabled: boolean;
  ftp_retry_count: number;
  ftp_retry_delay: number;
  ftp_timeout: number;
  // MQTT relay settings
  mqtt_enabled: boolean;
  mqtt_broker: string;
  mqtt_port: number;
  mqtt_username: string;
  mqtt_password: string;
  mqtt_topic_prefix: string;
  mqtt_use_tls: boolean;
  mqtt_tls_verify?: boolean;
  // Home Assistant MQTT discovery for the relay (upstream #3724)
  mqtt_ha_discovery_enabled?: boolean;
  mqtt_ha_discovery_prefix?: string;
  // BIQU Panda Breath heaters on the relay broker (upstream #1466)
  panda_breath_enabled?: boolean;
  // External URL for notifications
  external_url: string;
  /** Host directory holding docker-compose.yml. ⚠️ Never read by BamDude —
   *  it only appears in the Settings update instructions. */
  docker_compose_dir: string;
  // Home Assistant integration
  ha_enabled: boolean;
  ha_url: string;
  ha_token: string;
  ha_url_from_env: boolean;
  ha_token_from_env: boolean;
  ha_env_managed: boolean;
  // File Manager / Library settings
  library_disk_warning_gb: number;
  library_all_files_recursive: boolean;
  // Camera view settings
  camera_view_mode: 'window' | 'embedded';
  // Preferred slicer (server-side / API sidecar)
  /** Where slicing RUNS — a separate axis from `preferred_slicer`, which only
   * says which slicer binary the sidecar drives. Only 'sidecar' exists today. */
  slice_engine?: 'sidecar' | 'browser';
  preferred_slicer: 'bambu_studio' | 'orcaslicer';
  // Desktop "Open in Slicer" override — null inherits from preferred_slicer (#1329)
  open_in_slicer?: 'bambu_studio' | 'orcaslicer' | null;
  // Server-side slicing (B.4): when true, the SliceModal entry points
  // appear in the file manager and archive context menus and the backend
  // dispatches via the configured sidecar URL below.
  use_slicer_api?: boolean;
  // Sidecar URLs for the OrcaSlicer / BambuStudio HTTP API. Empty = fall
  // back to env defaults configured on the server.
  orcaslicer_api_url?: string;
  bambu_studio_api_url?: string;
  // The sidecar at the address above, or the program installed on BamDude's own computer.
  slicer_source_orcaslicer?: SlicerSource;
  slicer_source_bambu_studio?: SlicerSource;
  // Minutes of SILENCE from the sidecar's progress channel before a slice is
  // abandoned — not a cap on how long a model may take. On a sidecar too old
  // to report progress it falls back to bounding total elapsed time.
  slicer_stall_timeout_minutes?: number;
  // Per-model auto-print G-code snippets (#422). JSON object keyed by printer
  // model name → { start_gcode, end_gcode }. Empty string = none configured.
  gcode_snippets?: string;
  // Prometheus metrics
  prometheus_enabled: boolean;
  prometheus_token: string;
  // Bed cooled threshold
  bed_cooled_threshold: number;
  // Minutes before a slicer pause at which the pause-coming-up event fires (0 = never)
  pause_warning_minutes: number;
  // Minutes a completed print may stay unchecked before its one reminder (5…10080)
  outcome_reminder_after_minutes: number;
  // Hours between repeated warnings about a plug whose energy counter stays stalled (0 = warn once)
  plug_stall_reminder_hours?: number;
  // Inventory low stock threshold
  low_stock_threshold: number;
  // Session policy (#1706, adapted): admin ceiling on session lifetime in hours (default 720 = 30d)
  session_max_hours: number;
  // Stock forecasting (upstream #1184): global floor applied on top of each SKU's lead time
  forecast_global_lead_time_days: number;
  location_sensor_poll_interval: number;
  location_sensor_alert_defaults: string;
  // User email notifications toggle
  user_notifications_enabled: boolean;
  // Admin-only: fill {submitted_by_email} in print notifications
  notification_submitter_email_enabled: boolean;
  // Default sidebar order (admin-set for all users)
  default_sidebar_order: string;
  // Staggered start settings (electrical load management for farms)
  stagger_enabled: boolean;
  stagger_concurrent: number;
  stagger_interval_minutes: number;
  stagger_wait_for_bed: boolean;
  stagger_strict_for_direct_dispatch: boolean;
  // ETA forecast allowances (vault 60-specs/farm-forecast-v2-spec 7)
  forecast_upload_seconds: number;
  forecast_plate_clear_minutes: number;
  forecast_operator_absence_enabled: boolean;
  forecast_operator_absence_start: string;
  forecast_operator_absence_end: string;
  forecast_operator_timezone: string;
  // Staggered start by group (electrical phases). The id lists are JSON arrays
  // kept as strings on the wire, like every structured setting here.
  stagger_split_by_tags: boolean;
  stagger_group_tag_ids: string;
  stagger_tag_limits: string;
  stagger_split_by_location: boolean;
  stagger_group_location_ids: string;
  stagger_location_limits: string;
  /** What a printer adds to its groups while it heats: its own `stagger_load`, its model's number here (JSON object), the default. */
  stagger_default_load: number;
  stagger_model_loads: string;
  // LDAP authentication
  ldap_enabled: boolean;
  ldap_server_url: string;
  ldap_bind_dn: string;
  ldap_bind_password: string;
  ldap_search_base: string;
  ldap_user_filter: string;
  ldap_security: string;
  ldap_group_mapping: string;
  ldap_auto_provision: boolean;
  ldap_default_group: string;
  // Scheduled local backup (#884)
  local_backup_enabled: boolean;
  local_backup_schedule: string;
  local_backup_time: string;
  local_backup_retention: number;
  local_backup_path: string;
  // Obico AI failure detection (#172)
  obico_enabled: boolean;
  obico_save_detections?: boolean;
  obico_ml_url: string;
  /** BamDude's own address as the ML API reaches it; empty = External URL. */
  obico_snapshot_base_url?: string;
  obico_ml_token: string;
  obico_sensitivity: 'low' | 'medium' | 'high';
  obico_action: 'notify' | 'pause' | 'pause_and_off';
  obico_poll_interval: number;
  obico_enabled_printers: string;
  // OctoEverywhere AI failure detection (upstream Bambuddy). The key is write-only:
  // reads carry `octoeverywhere_api_key_configured` instead.
  octoeverywhere_enabled: boolean;
  octoeverywhere_api_key?: string;
  octoeverywhere_confidence: OctoEverywhereConfidence;
  octoeverywhere_action: 'notify' | 'pause' | 'pause_and_off';
  octoeverywhere_poll_interval: number;
  octoeverywhere_enabled_printers: string;
}

export type OctoEverywhereConfidence = 'lowest' | 'low' | 'medium' | 'high' | 'highest';

/** A printer's WLED preset per state (N02, upstream #3124); null = no preset for that state. */
export interface WLEDPresets {
  idle: number | null;
  prepare: number | null;
  printing: number | null;
  paused: number | null;
  finished: number | null;
  error: number | null;
  queue_waiting: number | null;
  filament_problem: number | null;
  hms_error: number | null;
  offline: number | null;
}

export interface WLEDConfig {
  enabled: boolean;
  base_url: string | null;
  presets: WLEDPresets;
  finished_timeout_seconds: number | null;
}

export interface WLEDPreset {
  id: number;
  name: string;
}

export interface WLEDConnectionInfo {
  name: string | null;
  version: string | null;
}

export type ModelDispatchOrder = 'fewest_hours' | 'most_hours' | 'least_recently_used' | 'priority';

export type AppSettingsUpdate = Partial<AppSettings> & {
  secret_actions?: Record<string, SecretAction>;
  mcp_http_risk_acknowledged?: boolean;
  mcp_http_trusted_network_acknowledged?: boolean;
};

// Obico AI failure detection (#172)
export interface ObicoDetectionEvent {
  id?: string;
  state?: string;
  printer_id: number;
  task_name: string;
  timestamp: string;
  current_p: number;
  score: number;
  class: 'safe' | 'warning' | 'failure';
  detections: number;
}

export interface ObicoSavedEvent extends ObicoDetectionEvent {
  id: string;
  state: 'writing' | 'ready' | 'unavailable' | 'deleting';
}

export interface ObicoHistoryPage {
  items: ObicoSavedEvent[];
  next_cursor: string | null;
  saved_count: number;
  total_count: number;
  oldest_saved_at: string | null;
}

export interface ObicoEventDetail extends ObicoSavedEvent {
  width: number;
  height: number;
  profile: string;
  invalid_boxes: number;
  raw_boxes: [string, number, number[]][];
  boxes: { label: string; confidence: number; xyxy: [number, number, number, number] }[];
  facts: {
    frame_source?: string;
    frame_obtained_at?: string;
    buffer_received_at?: string | null;
    buffer_age_seconds?: number | null;
    captured_at: null;
    association?: string;
  };
}

export interface ObicoStatus {
  storage?: { state: string; reason: string | null; dropped: Record<string, number>;
    used_bytes: number; max_bytes: number; max_events: number; max_days: number } | null;
  is_running: boolean;
  last_error: string | null;
  /** `class`: safe / warning / failure — a verdict; `error` — the last poll
   * produced none (`error` says why, withheld without settings:read);
   * `unknown` — watched, no result yet (upstream #2952). */
  per_printer: Record<string, { class: string; frame_count: number; score: number; error?: string | null }>;
  /** `pause`: the score a pausing action waits for; `high` is the alert level. */
  thresholds: { low: number; high: number; pause?: number };
  history: ObicoDetectionEvent[];
  enabled: boolean;
  ml_url: string;
  sensitivity: 'low' | 'medium' | 'high';
  action: 'notify' | 'pause' | 'pause_and_off';
  poll_interval: number;
  external_url_configured: boolean;
}

/** The printer-card view of AI detection: live classification only, no
 * configuration. Served by a route that needs printers:read rather than
 * settings:read, so an operator can see the badge without being handed the ML
 * URL (#1546). `monitored_printers: null` means every printer is monitored. */
export interface ObicoPrinterStatus {
  enabled: boolean;
  monitored_printers: number[] | null;
  /** `class`: safe / warning / failure — a verdict; `error` — the last poll
   * produced none (`error` says why, withheld without settings:read);
   * `unknown` — watched, no result yet (upstream #2952). */
  per_printer: Record<string, { class: string; frame_count: number; score: number; error?: string | null }>;
  last_error: string | null;
}

// OctoEverywhere AI failure detection (upstream Bambuddy)
export interface OctoEverywhereDetectionState {
  /** safe / warning / failure — the Gadget API's verdict; `error` — no verdict (`error` says why,
   * withheld without settings:read); `unknown` — watched, no result yet. */
  class: string;
  print_quality: number | null;
  frame_count: number;
  error?: string | null;
  error_code?: string | null;
}

export interface OctoEverywhereStatus {
  is_running: boolean;
  last_error: string | null;
  last_error_code: string | null;
  per_printer: Record<string, OctoEverywhereDetectionState>;
  history: { printer_id: number; task_name: string; timestamp: string; class: 'warning' | 'failure'; print_quality: number | null }[];
  enabled: boolean;
  api_key_configured: boolean;
  confidence: OctoEverywhereConfidence;
  action: 'notify' | 'pause' | 'pause_and_off';
  poll_interval: number;
}

export interface OctoEverywherePrinterStatus {
  enabled: boolean;
  monitored_printers: number[] | null;
  per_printer: Record<string, OctoEverywhereDetectionState>;
  last_error: string | null;
  last_error_code: string | null;
}

export interface OctoEverywhereTestConnection {
  ok: boolean;
  status_code: number | null;
  error: string | null;
  error_code: string | null;
}

export interface ObicoTestConnection {
  ok: boolean;
  status_code: number | null;
  body: string | null;
  error: string | null;
}

// MQTT relay status
export interface MQTTStatus {
  enabled: boolean;
  connected: boolean;
  broker: string;
  port: number;
  topic_prefix: string;
}

// Cloud types
// Cam Wall kiosk feed (upstream #2531). Exactly what a wall tile draws and
// nothing more — deliberately no serial_number / ip_address (a kiosk URL on a
// lobby screen is about as private as a sticky note), and deliberately no print
// filename: a token wall never names the part to the room.
export interface CamWallPrinter {
  id: number;
  name: string;
  camera_rotation: number;
  connected: boolean;
  state: string | null;
  progress: number | null;
  remaining_time: number | null;
  layer_num: number | null;
  total_layers: number | null;
  total_layers_source?: 'mqtt' | 'file' | 'unknown';
  hms_errors: HMSError[];
  // A queue job heating the printer (upstream #3839): the stage and its soak only.
  queue_preheat?: Pick<QueuePreheat, 'stage' | 'soak_seconds' | 'soak_ends_at'> | null;
  // Stack entries the operator hid on this printer until the printer drops
  // them — excluded from hms_errors, listed here so the modal can un-hide.
  hms_muted?: HMSError[];
}

// Streaming-overlay feed (upstream #2613). The subset of print state the
// /overlay page draws for one printer, served behind an `overlay`-scoped token
// so OBS embeds with no login session can read it. It names the file being
// printed, which is why the scope is separate from `camera_stream`.
export interface OverlayStatus {
  id: number;
  name: string;
  /** The model's short display name (`show=model`). Absent on an older server. */
  model?: string | null;
  camera_rotation: number;
  connected: boolean;
  state: string | null;
  current_print: string | null;
  gcode_file: string | null;
  progress: number | null;
  remaining_time: number | null;
  layer_num: number | null;
  total_layers: number | null;
  total_layers_source?: 'mqtt' | 'file' | 'unknown';
  stg_cur_name: string | null;
  /** ⚠️ An ALLOW-LIST, not the printer's temperature dict: that one doubles as
   *  the MQTT client's working memory and carries derived flags and private
   *  timestamps. An overlay token is a narrower grant than a login, so it gets
   *  exactly what the overlay draws. Chamber keys are absent on models with no
   *  real chamber sensor. */
  temperatures: Record<string, number>;
  time_format: 'system' | '12h' | '24h';
  /** Whether this printer's camera stream is alive — the overlay's token
   *  cannot read the session's camera status route, and a stream the server
   *  ends cleanly fires nothing on the image. Absent on an older server. */
  camera?: { active: boolean; stalled: boolean; viewer_attached?: boolean | null };
  /** The installation's logo for `logo=1`: its revision, or null when none is
   *  saved. The overlay asks for exactly that revision under its own token
   *  instead of probing. Absent on an older server. */
  logo?: { revision: string } | null;
}

/** Whether the installation has a logo for the stream overlay, and which. */
export interface OverlayLogoInfo {
  exists: boolean;
  revision: string | null;
}

export interface CloudAuthStatus {
  is_authenticated: boolean;
  email: string | null;
  region?: 'global' | 'china' | null;
  /** A credential is stored but Bambu no longer accepts it. The login form looks
   *  the same as "never signed in", but only this case deserves an explanation
   *  for why it reappeared. */
  sign_in_expired?: boolean;
}

export interface CloudLoginResponse {
  success: boolean;
  needs_verification: boolean;
  message: string;
  verification_type?: 'email' | 'totp' | null;
  tfa_key?: string | null;
  /**
   * Machine-readable cause of a failure. 'captcha' means Bambu's anti-abuse
   * layer is challenging this network and no credential will be accepted until
   * it clears — the UI must explain that in place rather than toast `message`.
   */
  reason?: 'captcha' | string | null;
}

// ── Cloud Link ─────────────────────────────────────────────
// Pairing this farm with the BamDude portal. A different question from the
// Bambu / Orca cloud logins below: those sign us in to somebody else's cloud,
// this one decides that somebody else's cloud may reach in here.
//
// `paired`, `enabled` and `connected` are three separate answers — holding a
// credential, choosing to use it, and currently having a socket — and
// `revoked` is a fourth that the portal decides on its own. The settings panel
// offers a different repair for each, so none of them collapse into one flag.
export interface CloudLinkStatus {
  enabled: boolean;
  paired: boolean;
  connected: boolean;
  portal_url: string;
  instance_id: string | null;
  last_connected_at: string | null;
  /** Free text from the link itself — English, not a localised message. */
  last_error: string | null;
  revoked: boolean;
  /** The allowlist **as saved**, which is what the checkboxes reflect. */
  published_printer_ids: number[];
  /** A person agreed that the portal is told the serials of the opened printers. */
  serials_agreed: boolean;
  /** Places taken in the package, as the portal last said; `null` – it does not count them. */
  places: CloudLinkPlaces | null;
  /** With `places`: the word beside each opened printer, by its id. */
  printer_slots: Record<string, string>;
}

/** `of: null` – no limit. */
export interface CloudLinkPlaceCount {
  taken: number;
  of: number | null;
}

export interface CloudLinkPlaces {
  total: CloudLinkPlaceCount;
  farm: CloudLinkPlaceCount;
  /** When the first place of a printer taken off comes free. */
  frees_at: string | null;
}

export interface CloudLinkAuditEntry {
  ts: string;
  /** `'up'` — we told the portal; `'down'` — the portal asked us. */
  direction: string;
  kind: string;
  summary: string;
  ok: boolean;
}

export interface CloudLinkAuditPage {
  items: CloudLinkAuditEntry[];
  /** Rows in the whole audit, not on this page — sizes the pager. */
  total: number;
  page: number;
  page_size: number;
}

// Orca Cloud types — paste-flow PKCE handshake against auth.orcaslicer.com.
// See backend/app/services/orca_cloud.py for the deep dive on why this
// flow is paste-based rather than callback-based.
export interface OrcaDeviceStartResponse {
  user_code: string;
  verification_uri: string;
  verification_uri_complete: string;
  interval: number;
  expires_in: number;
}

export type OrcaDevicePollStatus =
  | 'authorization_pending'
  | 'slow_down'
  | 'access_denied'
  | 'expired_token'
  | 'complete';

// 3D Filament Profiles (upstream #2981): a person's device-flow connection, the
// filament lookup and the 3DFP filament a spool is linked to.
export interface ThreeDfpDeviceStartResponse {
  user_code: string;
  verification_uri: string;
  verification_uri_complete: string;
  interval: number;
  expires_in: number;
}

export type ThreeDfpDevicePollStatus = OrcaDevicePollStatus;

/** A person's DrukArmy connection as BamDude has it stored. */
export interface DrukArmyStatus {
  connected: boolean;
  /** There was a connection and DrukArmy no longer accepts it; `name` says whose. */
  ended: boolean;
  /** The nickname, or the account's code without one; null until it was read. */
  name: string | null;
  code: string | null;
  connected_at: string | null;
  valid_until: string | null;
  /** The code being approved; `expires_in` counts from the answer. */
  pairing: { user_code: string; verification_uri: string; expires_in: number } | null;
  /** The last code ran out unseen; the next poll says so and removes it. */
  pairing_expired: boolean;
  /** After a restore: BamDude asks DrukArmy nothing by itself until an administrator says so. */
  sync_held: boolean;
}

export type DrukArmyPollStatus =
  | 'authorization_pending'
  | 'access_denied'
  | 'expired_token'
  | 'invalid_scope'
  | 'complete';

/** One text in the languages DrukArmy keeps; either may be missing. */
export interface DrukArmyText {
  uk: string | null;
  en: string | null;
}

export type DrukArmySection = 'engineering' | 'medical' | 'mockups' | 'international' | 'quality';

/** A print request as the list shows it. Weights are grams of one product, sizes are millimetres. */
export interface DrukArmyRequest {
  id: number;
  code: string | null;
  name: DrukArmyText;
  category: string | null;
  /** A key for `drukarmyPictureUrl`. */
  picture: string | null;
  options: { name: DrukArmyText; value: DrukArmyText }[];
  priority: string | null;
  highlight: string | null;
  difficulty: string | null;
  for_experienced: boolean;
  optimized: boolean;
  has_check_video: boolean;
  post_processing: boolean;
  plastic_return: boolean;
  quantity: number | null;
  minimum: number | null;
  /** Each includes the next: what is shipped was printed, what is printed was reserved. */
  reserved: number;
  printed: number;
  shipped: number;
  /** The day DrukArmy would like it by, a guide and not a limit. */
  deadline: string | null;
  created_at: string | null;
  region: string | null;
  locality: string | null;
  country: string | null;
  weight: number | null;
  width: number | null;
  length: number | null;
  height: number | null;
  colors: string[];
  nozzles: string[];
  materials: string[];
  supports: boolean | null;
  note: DrukArmyText;
}

export interface DrukArmyRequestPage {
  items: DrukArmyRequest[];
  total: number;
  page: number;
  pages: number;
}

/** `*_html` is DrukArmy's markup as it came: it is cleaned where it is shown. */
export interface DrukArmyRequestDetail extends DrukArmyRequest {
  pictures: { small: string; large: string }[];
  files: { name: string; size: number | null; url: string }[];
  description_html: DrukArmyText;
  product_html: DrukArmyText;
  contribution_html: DrukArmyText;
  post_processing_html: DrukArmyText;
  variant_html: DrukArmyText;
  supports_weight: number | null;
  infill: string | null;
  infill_type: DrukArmyText;
  layer_height: string | null;
  walls: string | null;
  top_layers: string | null;
  bottom_layers: string | null;
}

/** Where a person's PrintArmy files go; `path` is null when they do not reach the folder any more. */
export interface DrukArmyFolderSetting {
  kind: 'own' | 'shared' | 'picked';
  folder_id: number | null;
  path: string | null;
}

/** What the order's line says besides the take; `material` is the farm's word, `material_name` DrukArmy's.
 *  `separate_product` – make a product of its own, though one here has the code as its SKU. */
export interface DrukArmyLineWish {
  material: string | null;
  material_name: string | null;
  color: string | null;
  separate_product?: true;
}

/** The product a take of a code goes into: by its SKU alone, or `linked` by an earlier take. */
export interface DrukArmyKnownProduct {
  id: number;
  name: string;
  linked: boolean;
}

/** `taken`: DrukArmy gave it and no order was made, `reason` says why. `lost`: it did not answer, and
 *  nobody knows yet whether there is a take. `already`: nothing was taken, for the person has takes of
 *  the request that were not named: `own`, the newest first, each with its order if there is one. */
export interface DrukArmyTakeResult {
  state: 'ordered' | 'taken' | 'lost' | 'already';
  take_id: number | null;
  project_id: number | null;
  reason: string | null;
  own: { take_id: number; reserved: number; shipped: number; project_id: number | null }[];
}

export interface DrukArmyLinkOption {
  project_id: number;
  line_id: number;
  product_id: number;
  name: string;
  product: string;
  quantity: number;
  issued: number;
}

/** A take with something left to ship and no order here. */
export interface DrukArmyUnorderedTake {
  take_id: number;
  request_id: number;
  code: string;
  name: DrukArmyText;
  options: DrukArmyRequest['options'];
  reserved: number;
  shipped: number;
  minimum: number | null;
  deadline: string | null;
  materials: string[];
  /** Something is left of it, and no report on its way stands in the way of a new order. */
  can_order: boolean;
  /** Something is left of it to give back. */
  can_refuse: boolean;
  /** The reports that did not go yet. */
  shipments: DrukArmyShipment[];
}

/** A photo or a video of what was printed for an order; it belongs to one report, to one test print or to none. */
export interface DrukArmyPhoto {
  id: number;
  name: string | null;
  width: number;
  height: number;
  /** The report it goes with; null – no parcel yet. */
  report_id: number | null;
  /** The test print it goes with. */
  sample_id: number | null;
  /** DrukArmy has it, as a file of that test print. */
  arrived: boolean;
  /** False while that report or that test print is on its way. */
  removable: boolean;
  /** Null – a photo. */
  video: {
    state: 'processing' | 'ready' | 'failed';
    seconds: number | null;
    /** How much of it is processed; null – it waits for its turn, or is not being processed. */
    percent: number | null;
    /** Why it was not made. */
    failure: string | null;
  } | null;
  created_at: string;
}

/** Why a test print was returned, and where DrukArmy writes how to put it right. */
export interface DrukArmyReason {
  text: DrukArmyText;
  article: DrukArmyText;
}

/** One test print of an order: what was sent, how far it is, and what the curator said of it. */
export interface DrukArmySample {
  id: number;
  state: 'waiting' | 'refused' | 'there' | 'ended';
  created_at: string;
  created_by: string | null;
  minutes: number | null;
  comment: string;
  /** With those that did not go: they are not `arrived`. */
  files: DrukArmyPhoto[];
  /** What of it is being sent now; of photos – which of how many. */
  going: 'fields' | 'video' | 'photo' | 'answer' | null;
  number: number | null;
  of: number | null;
  waits_for_video: boolean;
  reason: string | null;
  verdict: 'accepted' | 'rejected' | null;
  reasons: DrukArmyReason[];
  words: string | null;
  answered_at: string | null;
  actions: ('retry' | 'change' | 'drop')[];
}

/** Where the quality check of an order's take stands, as it was last read. */
export interface DrukArmyCheck {
  /** Whose turn it is: `needed` and `rejected` – the maker's, `curator` – the curator's. `over` – the take ended. */
  state: 'needed' | 'going' | 'curator' | 'rejected' | 'accepted' | 'over';
  /** What DrukArmy has, however it got there. */
  photos_there: number;
  videos_there: number;
  /** Of a take that is returned; an older refusal is with its own try. */
  reasons: DrukArmyReason[];
  words: string | null;
  /** The product itself is passed already: a returned take of it opens with one photo. */
  passed: boolean;
  /** The curator has shown what is looked at. */
  has_video: boolean;
  /** How many photos a new test print needs; 1 – one file of any kind. */
  at_least: number;
  /** The one the state is about: on its way, before the curator, or answered last. */
  sample: DrukArmySample | null;
  earlier: DrukArmySample[];
  /** `full` – the order has as many as may wait; `unavailable` – the server cannot make them. */
  videos: 'yes' | 'full' | 'unavailable';
  actions: ('send' | 'more')[];
}

/** What goes to the curator: photos and a video among them. The comment takes the place of what is written there. */
export interface DrukArmySampleBody {
  photos: number[];
  minutes: number | null;
  comment: string;
}

/** What the window of a test print opens with. */
export interface DrukArmySampleWindow {
  /** Why what is written on the site was not read just now: it will be replaced. */
  not_read: 'held' | 'no_answer' | 'disconnected' | null;
  comment: string;
  minutes: number | null;
  passed: boolean;
  at_least: number;
  /** The model the order was last printed on. */
  printer: string | null;
}

/** One kit of what the take is of, as the order's plan would print it. */
export interface DrukArmySampleKit {
  /** The take's line; null – it is gone. */
  line_id: number | null;
  /** The order's other lines of the same product. */
  others: number[];
  /** Nothing when a part of it has no sliced plate. */
  rows: PlanRow[];
  minutes: number | null;
  /** Something of the line is queued or printing already. */
  busy: boolean;
}

/** `np` – Nova Post, `datn` – any other way. */
export type DrukArmyMethod = 'np' | 'datn';

/** What a dispatch note tells DrukArmy beside its quantity and its waybill. */
export interface DrukArmyReportBody {
  method: DrukArmyMethod;
  photos: number[];
  comment: string | null;
}

export type DrukArmyShipmentAction =
  | 'report' | 'waybill' | 'change' | 'retry' | 'without_waybill' | 'drop' | 'answer' | 'issue' | 'note';

/** One parcel of a take: a dispatch note with the report it has, if any, or a report made on DrukArmy's
 *  site (`issue_id` is null). What this reader may do about it is the server's word. */
export interface DrukArmyShipment {
  report_id: number | null;
  issue_id: number | null;
  issue_code: string | null;
  quantity: number;
  /** Its maker changed it on the site; null – the same. */
  quantity_there: number | null;
  /** DrukArmy's own number of the report. */
  code: string | null;
  /** `np`, `datn`, or another of theirs. */
  method: string | null;
  comment: string | null;
  /** The dispatch note's. */
  waybill: string | null;
  /** The report's, where it is another one. */
  waybill_there: string | null;
  /** Where the parcel is and what the recipient made of it, in DrukArmy's words. */
  parcel: string | null;
  quality: string | null;
  rejected: number;
  /** `none` – nobody reported it; `waiting` – it goes by itself; `asking` – is it `asks`?; `refused`. */
  state: 'none' | 'waiting' | 'asking' | 'refused' | 'there';
  /** Why it does not go; of one that is there – why its waybill was not accepted. */
  reason: string | null;
  /** The report on the site that may be this one, as a person would know it there. */
  asks: { number: number; code: string | null; waybill: string | null; made_at: string | null } | null;
  photos: DrukArmyPhoto[];
  /** Of a report made on the site: the notes without a report that may be it. */
  may_be: { issue_id: number; issue_code: string }[];
  actions: DrukArmyShipmentAction[];
}

/** What the window that issues the goods starts from. */
export interface DrukArmyShipping {
  /** Why no report can be written now; null – one can. */
  why_not: 'not_accepted' | 'not_connected' | null;
  /** The take was cancelled: a report is accepted all the same. */
  cancelled: boolean;
  /** This person's last way of sending. */
  method: DrukArmyMethod;
  /** The product whose units are reported; null – it cannot be told. */
  product_id: number | null;
  /** DrukArmy's own code of it, for the words on the parcel. */
  product_code: string | null;
}

/** Who a parcel goes to, as DrukArmy says it now. Stored nowhere. */
export interface DrukArmyRecipient {
  name: string | null;
  phone: string | null;
  delivery_method: string | null;
  delivery_details: string | null;
  /** Whole, what a field of the dispatch note cannot hold, and the recipient's remark. */
  rest: string | null;
}

/** A file one unit is printed from. */
export interface DrukArmyOrderFile {
  /** `PrintGroupFile.drukarmy_file` of the print group it stands in. */
  id: number;
  name: string;
  qty: number;
  /** `unknown`: whoever took the request is deleted. */
  state: 'waiting' | 'loading' | 'ready' | 'failed' | 'withheld' | 'unknown';
  /** Beside `ready`: why DrukArmy's newer version was not loaded, or cannot be. */
  error: string | null;
  /** DrukArmy has another version than the library. */
  newer: boolean;
  /** That one is on its way. */
  updating: boolean;
  /** Null too when the reader may not see it. */
  library_file_id: number | null;
  params: PartPrintParams | null;
  /**
   * Of a ready 3MF, how the order is made of it: `waits` for the file, by its `parts`, or as the one part it was taken
   * for – a person `changed` that part, units of the line have `moved` already, or it was `unread`.
   */
  parts: 'waits' | 'held' | 'parts' | 'changed' | 'moved' | 'unread' | null;
  /** What one unit takes of it; `by_model` – the list has its model too, and that one says how many are needed. */
  contents: { name: string; count: number; by_model: boolean }[] | null;
  /** The file before it that holds the same: this one adds nothing. */
  same_as: string | null;
  /** The list has none of it any more. */
  left: boolean;
}

/** How PrintArmy's list of files differs from the order's now: how many changes of each kind. */
export interface DrukArmyChangesLine {
  added: number;
  removed: number;
  count: number;
  params: number;
  contents: number;
  /** And how many files they are of. */
  files: number;
  /** Its person has looked at them all and left the order as it is. */
  settled: boolean;
  /** PrintArmy shows the list to who took the request: the window is theirs. */
  can_open: boolean;
}

/** One change of a request's list of files beside the order. */
export interface DrukArmyFileChange {
  id: string;
  kind: 'added' | 'removed' | 'count' | 'params' | 'contents';
  name: string;
  /** How many of the file one unit takes, in the order and at PrintArmy. */
  was: number | null;
  now: number | null;
  params: { was: PartPrintParams | null; now: PartPrintParams | null } | null;
  /** What stands on the plates of a ready 3MF: names and copies. */
  contents: { was: [string, number][]; now: [string, number][] } | null;
  /** The order's own count of the part, when a person changed it. */
  ours: number | null;
  /** Offered with a tick. */
  ticked: boolean;
  /** Why it cannot be ticked: nothing to print would be left in the order. */
  locked: 'last_part' | null;
}

/** Units of the line have moved already, so it is made of what they were. */
export interface DrukArmyMovedLine {
  issued: number;
  /** Finished, and on the shelf for the order. */
  ready: number;
  left: number;
  /** The request can be taken once more. */
  open: boolean;
}

/** What the ticks would make of the order. */
export interface DrukArmyFileResult {
  /** How many units its prints and its stock make, now and then. */
  before: number;
  after: number;
  /** The printed number at PrintArmy, when it would become another by them. */
  printed: number | null;
  /** The parts there would not be enough of for the units there are now. */
  missing: string[];
  /** Printed for the order, and needed no more. */
  surplus: { name: string; count: number }[];
}

/** How a request's list of files differs from the order now, and what the offered ticks would do. */
export interface DrukArmyFileChanges {
  /** What of the list, and what of the order and its product, was compared. */
  digest: string;
  base: string;
  changes: DrukArmyFileChange[];
  moved: DrukArmyMovedLine | null;
  /** Null – there is nothing to apply, or the order is `moved`. */
  result: DrukArmyFileResult | null;
}

/** The changes a person ticked, of those they were shown. */
export interface DrukArmyFileChoice {
  digest: string;
  base: string;
  ticked: string[];
}

/** Something to know about how the order was made. */
export interface DrukArmyNote {
  code: string;
  file?: string;
  ours?: unknown;
  theirs?: unknown;
}

/** What a person decides between two quantities, in the order's units. */
export interface DrukArmyAsk {
  why: 'both' | 'lines' | 'unsure' | 'closes' | 'finished' | 'zero' | 'trouble' | 'cancelled' | 'nothing_left' | 'reopen' | 'left';
  /** What DrukArmy asks of the order. */
  theirs: number;
  /** The order's quantity may be sent there; false – only giving the take back does it. */
  keep: boolean;
  /** What DrukArmy's quantity makes of the line; null – which line, or whether, is the person's to say. */
  adopt: number | null;
  /** DrukArmy adds the number to the take and leaves it done. */
  stays_closed: boolean;
  /** Of a completed order: the take may be closed with what was shipped (`now`), or once its parcels on
   *  their way are there (`waits`); null – only giving it back closes it. */
  close: 'now' | 'waits' | null;
}

/** How the take of an order stood at DrukArmy when it was last read, and the order beside it. */
export interface DrukArmyOrderTake {
  take_id: number;
  /** application, accepted, rejected – in work; fulfilled, cancelled – over. */
  state: string;
  reserved: number;
  printed: number;
  shipped: number;
  read_at: string | null;
  /** What the order's lines ask for; null – no line of the take's product is left. */
  ours: number | null;
  /** The order asks for so many more than DrukArmy: defective ones; below zero – fewer, for they were
   *  shipped before the order was made. */
  correction: number;
  ask: DrukArmyAsk | null;
  /** The number on its way to DrukArmy. */
  sending: number | null;
  /** DrukArmy did not answer when it was asked last; BamDude asks again by itself. */
  no_answer: boolean;
  /** Why a side did not take the other's number. */
  trouble: string | null;
  /** The day after which DrukArmy cancels a take nobody seems to work on. */
  cancels_on: string | null;
  /** BamDude can reach DrukArmy for who took it. */
  connected: boolean;
  /** It is not over, and this person may give it back. */
  can_refuse: boolean;
  /** It was cancelled, the order is not, and this person may bring it back: with which quantity, and whether
   *  it is in work again or, with the request full, done. */
  restore: { quantity: number; then: 'work' | 'closed' } | null;
}

/** What an order knows of the request it was made of. */
export interface DrukArmyOrder {
  request_id: number;
  url: string;
  options: DrukArmyRequest['options'];
  taken_by: string | null;
  mine: boolean;
  /** The line the take has made; null – it is gone. */
  line_id: number | null;
  take: DrukArmyOrderTake;
  files: DrukArmyOrderFile[];
  notes: DrukArmyNote[];
  /** Null – the lists agree, or the order follows the list no more. */
  changes: DrukArmyChangesLine | null;
  /** Something is missing, and this person may ask for it again. */
  can_retry: boolean;
  /** DrukArmy has another version of something, and this person may ask for it. */
  can_update: boolean;
  sync_held: boolean;
  /** The take on DrukArmy's site, which shows it to its maker only. */
  take_url: string | null;
  shipments: DrukArmyShipment[];
  /** What belongs to no parcel and no test print yet. */
  photos: DrukArmyPhoto[];
  /** Null – the reader may not issue the order's goods. */
  shipping: DrukArmyShipping | null;
  /** Null – nobody checks it, and nothing of it went from here. */
  check: DrukArmyCheck | null;
}

export interface DrukArmyRequestFilters {
  materials: { id: number; name: string; count: number | null }[];
  regions: string[];
  counts: Partial<Record<DrukArmySection, number>>;
}

export interface ThreeDfpStatusResponse {
  connected: boolean;
  email: string | null;
  /** A token is stored for another 3DFP address than this server's: connect again. */
  reconnect: boolean;
}

export interface ThreeDfpAccount {
  email: string | null;
  plan: string | null;
  active_scopes: string[];
  quota: { limit: number | null; remaining: number | null; resets_at: string | null } | null;
  upgrade_url: string | null;
}

export interface ThreeDfpStore {
  region: string | null;
  price: number | null;
  currency: string | null;
  availability: string | null;
  updated_at: string | null;
  url: string;
}

export interface ThreeDfpFilament {
  id: number;
  brand_name: string | null;
  material: string | null;
  material_type: string | null;
  color: string | null;
  rgb: string | null;
  bambu_filament_id: string | null;
  discontinued: boolean;
  url: string | null;
  nominal_weight: number | null;
  spool_weight: number | null;
  temp_min: number | null;
  temp_max: number | null;
  stores: ThreeDfpStore[];
}

export type ThreeDfpInventory = 'inventory' | 'spoolman';

export interface OrcaDevicePollResponse {
  status: OrcaDevicePollStatus;
  connected: boolean;
  email: string | null;
  user_id: string | null;
}

export interface OrcaAuthStatusResponse {
  connected: boolean;
  email: string | null;
  user_id: string | null;
  /** granted scope of the pairing (e.g. "external_app:connect sync:write") */
  scope?: string | null;
}

// Kotushkin — filament prices in Ukrainian shops (backend/app/services/kotushkin.py).
// One connection per installation, RFC 8628 device pairing like Orca Cloud; the
// device code and the tokens never reach the browser.
export interface KotushkinPairing {
  user_code: string;
  verification_uri: string;
  verification_uri_complete: string;
  interval: number;
  expires_at: string;
}

export interface KotushkinStatus {
  connected: boolean;
  connected_at: string | null;
  /** Present only for callers with settings:update, so a reload continues the pairing. */
  pairing: KotushkinPairing | null;
  pairing_in_progress: boolean;
  /** Filament kinds whose prices were opened in the last 7 days (Kotushkin allows `max`). */
  items: { used: number; max: number; ids: number[]; next_free_at: string | null };
}

export type KotushkinPollStatus =
  | 'authorization_pending'
  | 'slow_down'
  | 'access_denied'
  | 'expired_token'
  | 'complete';

export interface KotushkinPollResponse {
  status: KotushkinPollStatus;
  connected: boolean;
  interval: number | null;
}

export interface KotushkinSearchItem {
  id: number;
  title: string | null;
  brand: string | null;
  material: string | null;
  color: string | null;
  weight_g: number | null;
  diameter: string | null;
  shops: number;
  url: string | null;
}

export interface KotushkinOffer {
  shop: string | null;
  title: string | null;
  price: number | null;
  old_price: number | null;
  per_kg: number | null;
  in_stock: boolean;
  url: string | null;
}

export interface KotushkinItem {
  id: number;
  title: string | null;
  brand: string | null;
  material: string | null;
  color: string | null;
  weight_g: number | null;
  url: string | null;
  price: number | null;
  per_kg: number | null;
  in_stock: boolean;
  price_min: number | null;
  price_max: number | null;
  offers: KotushkinOffer[];
}

// Orca profiles are shaped to match Bambu Cloud's SlicerSetting on the wire
// so the frontend can use the same visual components for both surfaces (cards,
// grouped sections, filter bar). Backend handles the source-specific
// transformation in routes/orca_cloud.py::_orca_to_setting.
export interface OrcaProfileMeta {
  setting_id: string;
  name: string;
  type: string;
  version: string | null;
  user_id: string | null;
  updated_time: string | null;
  is_custom: boolean;
  /** Filament presets only: the brand the preset carries. */
  filament_vendor?: string | null;
}

export interface OrcaProfileListResponse {
  filament: OrcaProfileMeta[];
  printer: OrcaProfileMeta[];
  process: OrcaProfileMeta[];
}

export interface OrcaProfileDetail {
  setting_id: string;
  name: string;
  type: string;
  version: string | null;
  base_id: string | null;
  update_time: string | null;
  setting: Record<string, unknown>;
}

export interface SlicerSetting {
  setting_id: string;
  name: string;
  type: string;
  version: string | null;
  user_id: string | null;
  updated_time: string | null;
  is_custom: boolean;
  /** Filament presets only: the brand the preset carries. */
  filament_vendor?: string | null;
}

export interface SpoolCatalogEntry {
  id: number;
  name: string;
  weight: number;
  is_default: boolean;
}

export interface StorageLocation {
  id: number;
  name: string;
  identifier: string | null;
  spool_count: number;
  sensor_count?: number;
  created_at: string;
  updated_at: string;
}

export interface ColorCatalogEntry {
  id: number;
  manufacturer: string;
  color_name: string;
  hex_color: string;
  material: string | null;
  is_default: boolean;
  /**
   * Optional comma-separated 6/8-char hex tokens (no leading `#`), up to
   * 8 stops. Empty / null = solid swatch (just hex_color). When set, the
   * Spool Form's catalog picker applies these gradient stops onto the
   * spool when this entry is clicked (#1340).
   */
  extra_colors?: string | null;
  /**
   * Optional visual effect tag (matte / silk / sparkle / wood / marble /
   * glow / dual-color / tri-color / multicolor / gradient). Empty / null
   * = no effect. Same `FILAMENT_EFFECT_OPTIONS` set the spool form uses.
   */
  effect_type?: string | null;
}

export interface ColorLookupResult {
  found: boolean;
  hex_color: string | null;
  material: string | null;
}

export interface SlicerSettingsResponse {
  filament: SlicerSetting[];
  printer: SlicerSetting[];
  process: SlicerSetting[];
}

export interface SlicerSettingDetail {
  message?: string | null;
  code?: string | null;
  error?: string | null;
  public: boolean;
  version?: string | null;
  type: string;
  name: string;
  update_time?: string | null;
  nickname?: string | null;
  base_id?: string | null;
  setting: Record<string, unknown>;
  filament_id?: string | null;
  setting_id?: string | null;
}

export interface SlicerSettingCreate {
  type: string;  // 'filament', 'print', or 'printer'
  name: string;
  base_id: string;
  setting: Record<string, unknown>;
  // The `lost_token` of an edit that lost its preset: what BamDude stored under the lost id follows the new one.
  replaces_token?: string;
}

export interface SlicerSettingUpdate {
  name?: string;
  setting?: Record<string, unknown>;
}

export interface SlicerSettingDeleteResponse {
  success: boolean;
  message: string;
}

// Built-in filament fallback (static table from backend)
export interface BuiltinFilament {
  filament_id: string;
  name: string;
  // A family the slicer no longer ships: named, never offered for a pick.
  retired?: boolean;
}

// Model sources with a catalogue (`/model-sources/{source}/…`) — Manyfold, a self-hosted model library.
export interface ModelSourceStatus {
  source: string;
  name: string;
  /** Has an administrator set the connection up at all? */
  configured: boolean;
  /** Connected and switched on. */
  usable: boolean;
  /** The source's own address, for "open there" links. */
  base_url: string | null;
  /** Streamed imports of the installation right now: running, waiting for a slot, and the limit. */
  imports?: { active?: number; waiting?: number; limit?: number };
}

/** One page as the SOURCE cut it: its page size, its totals. Never sorted or filtered here. */
export interface ModelSourcePage {
  total: number | null;
  page: number;
  pages: number | null;
  has_next: boolean;
  has_previous: boolean;
  /** `sensitive` only when the source's list says it; the model's own answer always does. */
  models: { id: string; name: string; sensitive?: boolean }[];
}

export interface ModelSourceFile {
  id: string;
  /** The source's display title — NOT the file name (two files may share it). */
  name: string;
  mime: string;
  importable: boolean;
  filename: string | null;
  size: number | null;
  presupported: boolean | null;
  /** False when the source lists the file but will not hand it to us. */
  available: boolean;
  /** True once the file's name and size were read from the source (a page of files at a time). */
  detailed: boolean;
}

export interface ModelSourceModel {
  id: string;
  name: string;
  caption: string | null;
  description: string | null;
  license: string | null;
  creator: string | null;
  tags: string[];
  sensitive: boolean;
  url: string | null;
  has_preview: boolean;
  /** EVERY file of the model. Names and sizes are read a page of importable files at a time. */
  files: ModelSourceFile[];
  /** The page of file details this answer read. */
  files_page: number;
  files_pages: number;
  /** The page to ask for next (`?files_page=N`); null when there is none. */
  files_next_page: number | null;
  already_imported: Record<string, { library_file_id: number; folder_id: number | null; filename: string }>;
}

export interface ModelSourceImportResponse {
  library_file_id: number;
  filename: string;
  folder_id: number | null;
  was_existing: boolean;
}

export interface ManyfoldConnection {
  enabled: boolean;
  url: string;
  client_id: string;
  /** Presence only — the secret is never sent back. */
  client_secret_configured: boolean;
}

export interface ManyfoldConnectionDraft {
  enabled?: boolean;
  url?: string;
  client_id?: string;
  client_secret?: string;
  secret_actions?: Record<string, SecretAction>;
}

export interface ManyfoldConnectionTest {
  ok: boolean;
  models: number | null;
  error: string | null;
  message: string | null;
}

// MakerWorld URL-paste import flow (B.5 — 0.5.x cycle).
export interface MakerworldStatus {
  has_cloud_token: boolean;
  can_download: boolean;
  /** A stored Bambu Cloud token exists but Bambu has rejected it — sign in again. */
  sign_in_expired?: boolean;
}

export interface MakerworldAlreadyImportedEntry {
  library_file_id: number;
  folder_id: number | null;
  filename: string;
}

export interface MakerworldResolvedModel {
  model_id: number;
  profile_id: number | null;
  design: Record<string, unknown>;
  instances: Array<Record<string, unknown>>;
  already_imported_library_ids: number[];
  // Per-variant dedupe map: profileId (stringified) → existing library row info.
  // Key "0" is reserved for legacy whole-model imports (no #profileId fragment).
  already_imported_by_profile_id: Record<string, MakerworldAlreadyImportedEntry>;
}

export interface MakerworldImportResponse {
  library_file_id: number;
  filename: string;
  folder_id: number | null;
  profile_id: number | null;
  was_existing: boolean;
}

export interface MakerworldRecentImport {
  library_file_id: number;
  filename: string;
  folder_id: number | null;
  thumbnail_path: string | null;
  source_url: string | null;
  created_at: string;
  title?: string | null;
  author_name?: string | null;
  sliced_for?: string | null;
  profile_id?: number | null;
  has_cover?: boolean;
  has_variant_cover?: boolean;
}

export interface MakerworldImportsPage {
  data: MakerworldRecentImport[];
  meta: {
    total: number;
    current_page: number;
    per_page: number;
    last_page: number;
  };
}

export type MakerworldImportsSortBy = 'date-desc' | 'date-asc' | 'name-asc' | 'name-desc';

export interface MakerworldImportsListParams {
  page?: number;
  per_page?: number;
  search?: string;
  sort_by?: MakerworldImportsSortBy;
}

// Local preset types (OrcaSlicer imports)
// The nozzle range a spool's filament carries (upstream #3769).
export interface PresetNozzleRange {
  nozzle_temp_min: number | null;
  nozzle_temp_max: number | null;
  source: 'system' | 'cloud' | 'local' | null;
}

export interface FilamentFamily {
  filament_id: string;
  ecosystem: string;
  alias: string;
  vendor: string | null;
  filament_type: string | null;
  origin: string; // 'system' | 'cloud_bambu' | 'cloud_orca' | 'authored' | 'local'
}

// Authoring (spec B): the Create Filament dialog contract.
export interface AuthoringOptions {
  filament_types: string[];
  push: Record<string, boolean>;
  /** BS printer PROFILE names ("Bambu Lab P1S 0.4 nozzle") — the authoring
   *  dialog targets profiles, not BamDude devices. */
  printer_names: string[];
}

export interface CreateFamilyRequest {
  vendor: string;
  filament_type: string;
  serial: string;
  printer_ids: number[];
  printer_names: string[];
  source_mode: 'type' | 'preset';
  source?: string | null;
  source_id?: string | null;
  push_to_bambu?: boolean;
  push_to_orca?: boolean;
  /** false = cloud-only creation (cloud-tab flows). */
  save_local?: boolean;
}

export interface ClonedRootOut {
  printer_id: number | null;
  printer_name: string | null;
  local_preset_id: number | null;
  preset_name: string | null;
  error: string | null;
}

export interface CreateFamilyResponse {
  filament_id: string;
  name: string;
  attached: boolean;
  roots: ClonedRootOut[];
  warnings: string[];
  push: Array<{ name?: string; status: string; setting_id?: string | null; detail?: string | null }> | null;
  push_orca: FamilyPushResult[] | null;
}

export interface FamilyPushResult {
  name?: string;
  status: string; // pushed | updated | up_to_date | conflict | error | overwritten | adopted
  setting_id?: string | null; // bambu leg
  profile_id?: string | null; // orca leg
  row_id?: number; // set on status=conflict — feeds push-resolve
  server_updated_time?: number | null;
  detail?: string | null;
  /** A renumbered copy: what still names its old id (`database`, `spoolman`). */
  references_left_behind?: string[];
}

export interface AuthoredFamilyPreset {
  row_id: number;
  name: string;
  bambu_pushed_id: string | null;
  bambu_dirty: boolean;
  orca_profile_id: string | null;
  orca_dirty: boolean;
}

export interface AuthoredFamily {
  filament_id: string;
  alias: string | null;
  vendor: string | null;
  filament_type: string | null;
  presets: AuthoredFamilyPreset[];
}

export interface FamilyPresetInfo {
  name: string;
  setting_id: string;
  nozzle_temp_min: number | null;
  nozzle_temp_max: number | null;
  compatible_printers: string[];
}

export interface LocalPreset {
  id: number;
  name: string;
  preset_type: string;
  source: string;
  filament_type: string | null;
  filament_vendor: string | null;
  nozzle_temp_min: number | null;
  nozzle_temp_max: number | null;
  pressure_advance: string | null;
  default_filament_colour: string | null;
  filament_cost: string | null;
  filament_density: string | null;
  compatible_printers: string | null;
  inherits: string | null;
  version: string | null;
  created_at: string;
  updated_at: string;
}

export interface LocalPresetDetail extends LocalPreset {
  setting: Record<string, unknown>;
}

export interface LocalPresetsResponse {
  filament: LocalPreset[];
  printer: LocalPreset[];
  process: LocalPreset[];
}

// =====================================================================
// Server-side slicing (B.4 — Phase 2 of 0.5.x cycle)
// =====================================================================

export type PresetSource = 'orca_cloud' | 'cloud' | 'local' | 'standard';

export interface PresetRef {
  source: PresetSource;
  id: string;
}

export type BedType =
  | 'Cool Plate'
  | 'Engineering Plate'
  | 'High Temp Plate'
  | 'Textured PEI Plate'
  | 'Supertack Plate'
  // OrcaSlicer's enum only: the backend refuses it (422) for Bambu Studio.
  | 'Textured Cool Plate';

/**
 * Why a preset's own values could not be read.
 *
 * ⚠️ Four causes, not one. The overwhelmingly common one has an obvious fix and
 * is not an edge case: a sidecar image older than `POST /profiles/resolve` is
 * the normal state for an install that has not rebuilt it, so collapsing them
 * into "could not be read" would show an amber warning on every slice with
 * nothing pointing at the sidecar.
 */
export type SlicerPresetValuesReason =
  | 'ok'
  | 'sidecar_outdated'
  | 'sidecar_unavailable'
  | 'not_configured'
  | 'preset_unresolved';

export interface SlicerPresetValues {
  /** False when the sidecar could not supply values; `values` is then empty. */
  resolved: boolean;
  /** Flattened key -> value map, in the string forms a process preset stores. */
  values: Record<string, string | string[]>;
  reason: SlicerPresetValuesReason;
  /** A resolved printer preset's extruders, as the nozzle plan reads them (G01·П1 §11); null when it
   * cannot read them. Absent for a process preset. */
  extruders?: SliceProfileExtruders | null;
}

/** Bambu Studio's nozzle flow classes, the names a slice's `nozzle_volume_type` takes. */
export type NozzleFlowName = 'Standard' | 'High Flow' | 'TPU High Flow' | 'TPU285' | 'E3D High Flow';

export interface SliceProfileExtruder {
  /** The slicer's extruder, from 1. */
  extruder: number;
  side: 'left' | 'right' | 'single' | 'rack';
  /** The flow classes the profile has a variant for on this extruder. */
  classes: NozzleFlowName[];
  default: string | null;
}

export interface SliceProfileExtruders {
  count: number;
  sides: SliceProfileExtruder[];
  /** An H2C's stand or a direct rack: no side is picked for a filament. */
  rack: boolean;
  direct_rack: boolean;
}

/** What a slice with the same body sends about the printers' nozzles (POST …/slice-plan). */
export interface SlicePlanPreview {
  extruders: {
    extruder: number;
    side: 'left' | 'right' | null;
    flow: string | null;
    /** `rack`: the hotends of that printer's direct rack, one per filament in `filaments`. */
    source: 'person' | 'printer' | 'rack' | 'project' | 'profile' | 'standard' | 'unread' | 'outdated' | 'none';
    printer_id: number | null;
    printer_name: string | null;
  }[];
  /**
   * One per filament (`index` from 1): the slicer extruder it goes to, and why; `sides` – the
   * extruders a filament setting typed for it is written for (G01·Н §12), `null` – any.
   */
  filaments: {
    index: number;
    side: number | null;
    reason: 'person' | 'plate' | 'size' | 'spool' | null;
    sides?: number[] | null;
    /** A direct rack's hotend it is cut for (from 1) and that hotend's flow; `null` – the slicer picks. */
    hotend?: number | null;
    hotend_flow?: string | null;
  }[];
  /** Slicer extruders a printer has at another nozzle size than the profile's. */
  closed_sides: number[];
  /** A slice of all plates sends one map that overrides every plate's own. */
  all_plates_note: boolean;
  /** Why the slice would be refused, in the reader's language. */
  refusal: string | null;
}

// --- Git backup restore ------------------------------------------------------

export type RestoreCategory = 'kprofiles' | 'settings' | 'spools' | 'archives';

export interface GitCommitInfo {
  sha: string;
  message: string;
  author: string;
  date: string;
}

export interface GitCommitListResponse {
  success: boolean;
  message: string;
  branch: string;
  commits: GitCommitInfo[];
}

export type GitRestoreParams = Record<string, string | number>;

export interface GitRestorePreviewCategory {
  category: RestoreCategory;
  available: boolean;
  item_count: number;
  /** English rendering. Used as i18next's defaultValue, never shown on its own. */
  detail: string | null;
  /** Key under backup.restoreFromGit.details, or null when there is no caveat. */
  detail_code: string | null;
  detail_params: GitRestoreParams;
}

export interface GitRestorePreview {
  success: boolean;
  message: string;
  ref: string;
  commit: GitCommitInfo | null;
  metadata_version: string | null;
  categories: GitRestorePreviewCategory[];
}

export interface GitRestoreRequest {
  ref?: string;
  categories: RestoreCategory[];
  overwrite_existing?: boolean;
}

export interface GitRestoreNote {
  code: string;
  params: GitRestoreParams;
  message: string;
}

export interface GitRestoreCategoryResult {
  restored: number;
  skipped: number;
  failed: number;
  notes: GitRestoreNote[];
}

export interface GitRestoreResponse {
  success: boolean;
  message: string;
  log_id: number | null;
  ref: string | null;
  results: Record<string, GitRestoreCategoryResult>;
}

export interface ObjectRotationEdit {
  instance_index: number;
  x: number;
  y: number;
  z: number;
  translate_x_mm?: number;
  translate_y_mm?: number;
}

export interface SliceRequest {
  // "Slice as designed" (upstream #2611). 3MF only: slice using the file's
  // embedded project_settings.config (the designer's own wall count, infill,
  // etc.) instead of the picked profile triplet. The preset refs are still
  // required by the backend validator but go unused on this path.
  use_embedded_settings?: boolean;
  /** Process setting keys the 3MF's designer changed away from the stock
   * preset, to carry onto the picked process profile (#2622). Authoritative:
   * a key not listed here is not applied. Mutually exclusive with
   * `use_embedded_settings`, which bypasses the process JSON entirely. */
  design_overrides?: string[];
  /** Per-slot filament colour as `#RRGGBB` / `#RRGGBBAA`, same plate order as
   * `filament_presets` (upstream 4f10d155, #2977). Neither slicer stores a
   * colour on a filament preset, so without it every sliced file records the
   * CLI's built-in #00AE42. An empty string hands that slot to the backend's
   * fallback chain (the preset's own default_filament_colour, then the source
   * plate's colour). */
  filament_colours?: string[];
  printer_preset_id?: number;
  process_preset_id?: number;
  filament_preset_id?: number;
  printer_preset?: PresetRef;
  process_preset?: PresetRef;
  filament_preset?: PresetRef;
  // Multi-color: one PresetRef per plate slot, in plate order. Always
  // preferred over the singular `filament_preset` when both are sent; the
  // backend validator promotes a singular into a one-element list when this
  // is omitted, so legacy single-color clients keep working unchanged.
  filament_presets?: PresetRef[];
  plate?: number;
  /** With plate 0 on a 3MF of several plates: a file per plate instead of one file with all (#2818). */
  one_file_per_plate?: boolean;
  export_3mf?: boolean;
  /** The user's own process-setting edits from the settings panel, as a sparse
   * `{option_key: value}` map. Applied after the source's support settings and
   * the designer's carried tweaks, so an explicit choice wins over both. */
  process_overrides?: Record<string, string | number | boolean | string[]>;
  /** Run the slicer's auto-arrange pass, repositioning objects on the bed.
   * Unions with the automatic cross-nozzle-class arrange rather than
   * replacing it — an unticked box cannot switch that one off. */
  auto_arrange?: boolean;
  /** Single objects turned and moved for this slice (#3971), each named by its build item's place in the
   * file (0 – an STL), in printer axes: degrees about X, then Y, then Z, and millimetres from where it stood.
   * The slicer's own orienting overrides the angles, its arranging the moves. */
  object_rotations?: ObjectRotationEdit[];
  /** 3MF only (#3865): copies of the one plate on the bed, repeated by the backend and arranged by the slicer. */
  copies?: number;
  /** Run the slicer's auto-orientation pass, rotating each object onto its
   * best-scoring orientation. User-driven only; nothing turns it on by
   * itself, since rotating a deliberately laid-out model is not a change to
   * make silently. */
  auto_orient?: boolean;
  // Per-job slicer override. When the user has both OrcaSlicer and
  // BambuStudio sidecars configured, the SliceModal exposes a radio so the
  // slicer can be picked per source file. Falls back to the global
  // preferred_slicer setting when omitted.
  slicer?: 'orcaslicer' | 'bambu_studio';
  // Bed plate override — forwarded to the sidecar as ``bedType``, becomes
  // ``--curr-bed-type`` on the slicer CLI. Without this the CLI falls back
  // to the source 3MF's per-plate bed_type (when present) and finally to
  // "Cool Plate" (the upstream default — wrong for X1/A1 users who actually
  // use Textured PEI / SuperTack).
  bed_type?: BedType;
  /** A flow class per slicer extruder: a person's pick by name, `null` for the plan to fill
   * (G01·П1). Sent only when a person changed one. */
  nozzle_volume_type?: (NozzleFlowName | null)[];
  /** A side per filament, in `filament_presets` order: 0 the plan decides, 1 / 2 the slicer's
   * extruder. Sent only when one is not 0. */
  filament_map?: (0 | 1 | 2)[];
  /** Mixes tuned for this slice only, each named by its slot IN THE FILE (G01·Н §10). */
  mix_edits?: MixEdit[];
  /** Physical slots added after the file's own, before its mixes (G01·Н §13): the mixes move up by
   * this many in the slice's numbering. */
  added_slots?: number;
  /** The Filament tab's values per entry of `filament_presets` (G01·Н §12): `null` for a slot left
   * to its profile. Written into the variant(s) the slot prints with. */
  filament_overrides?: (Record<string, string | string[]> | null)[];
  /** The designer's filament settings switched on per entry of `filament_presets`; values from the file. */
  filament_design_overrides?: (string[] | null)[];
}

/** One mix tuned in the Slice dialog: a field left out stays as the file has it (G01·Н §10). */
export interface MixEdit {
  slot: number;
  /** Whole percents, one per component, each at least 10, adding up to 100. */
  ratios?: number[];
  /** The first component's share at the bottom and at the top, each in [0.1, 0.9]. */
  gradient?: [number, number];
  /** Bambu Studio's gradient curve; `""` removes it. */
  curve?: string;
  per_part?: boolean;
}

/** The Slice dialog's mix preview (G01·Н §11): per sliced plate, the mixes it prints on this body's path. */
export interface SliceMixPreview {
  plates: {
    plate: number;
    mixes: {
      /** The mix's slot IN THE FILE. */
      slot: number;
      components: number[];
      /** The colour on this path. */
      colour: string;
      /** Fractions of 1 after the edits; empty when the file's do not match its components. */
      ratios: number[];
      gradient: [number, number] | null;
      curve: string;
      per_part: boolean;
      /** Why Bambu Studio would not slice it; null for a sound mix. */
      broken: 'component_missing' | 'component_not_physical' | 'types_differ' | 'diameters_differ' | null;
    }[];
    /** Mixed-colour sublayers on this slice; null when it cannot be known. */
    sublayer: boolean | null;
    variable_layer_height: boolean;
  }[];
  /** A refusal on the way, in the reader's language; one with a code also has its code and facts. */
  refusal: string | null;
  refusal_code?: string | null;
  refusal_facts?: Record<string, unknown>;
}

export type SlicerSource = 'sidecar' | 'installed';

/** What the slicer installed on BamDude's computer is doing; `available` – found, and not chosen; `off` – slicing on the server is. */
export type InstalledSlicerState =
  | 'available'
  | 'off'
  | 'ready'
  | 'starting'
  | 'restarting'
  | 'presets_downloading'
  | 'presets_failed'
  | 'not_found'
  | 'unsafe_location'
  | 'too_old'
  | 'runtime_missing'
  | 'failed'
  | 'unsupported_here';

export interface InstalledSlicer {
  state: InstalledSlicerState;
  /** Why the state is what it is, as a code. */
  reason: string | null;
  version: string | null;
  /** The version this BamDude was checked with. */
  checked_version: string | null;
  downloaded_bytes: number | null;
  restarts: number;
  /** Its service is a sidecar of our own; null while it does not run. */
  sidecar_version: number | null;
  /** The program's folder. Administrators only. */
  path?: string | null;
}

/** Where each slicer runs, and the one installed on this computer whether it is chosen or not. */
export type SlicerSources = Record<'orcaslicer' | 'bambu_studio', { source: SlicerSource; installed: InstalledSlicer }>;

/** An installed slicer's answer has no address; it has the fields of `InstalledSlicer` instead. */
export interface SlicerHealth extends Partial<Omit<InstalledSlicer, 'version' | 'path'>> {
  healthy: boolean;
  source?: SlicerSource;
  url: string | null;
  version?: string | null;
  error?: string;
  // The sidecar's own code version (not the slicer's `version`), the one this
  // backend needs, and whether the running sidecar is older. Sent for a
  // healthy sidecar only; `sidecar_version` is null for an image built before
  // the version existed, which counts as older.
  sidecar_version?: number | null;
  sidecar_required?: number;
  sidecar_outdated?: boolean;
}

// GET /api/v1/slicer/presets — unified listing across cloud / local / standard.
export type SlicerCloudStatus = 'ok' | 'not_authenticated' | 'expired' | 'unreachable';

// On-demand resolution of one filament preset's flow-rate-relevant
// metadata — returned by GET /slicer/filament-preset/info. The /slicer/
// presets listing is thin for cloud / standard tiers; this fills in the
// fields the Flow Rate verify-download page needs to auto-prefill.
export interface FilamentPresetInfo {
  flow_ratio: number | null;
  filament_type: string | null;
}

export interface UnifiedPreset {
  id: string;
  name: string;
  source: PresetSource;
  // Populated for the filament slot only — used by the SliceModal multi-color
  // pre-pick to score presets against each plate slot's required (type,
  // colour). Optional because the bundled / standard tier rarely carries a
  // colour (colour is a runtime spool attribute on Bambu).
  filament_type?: string | null;
  filament_colour?: string | null;
  // The filament preset's stored ``filament_flow_ratio`` — Flow Rate's
  // verify-download page auto-prefills the baseline input with this so
  // the operator doesn't have to retype their filament's current value.
  // Populated for local-preset filament entries; ``null`` for cloud /
  // standard (the listing doesn't resolve the full JSON for those).
  filament_flow_ratio?: number | null;
  // Own compatible-printer list (process / filament slots). Thin entries
  // may inherit compatibility from the preset they were saved from.
  compatible_printers?: string[] | null;
  // Name of the preset a custom preset was saved from.
  inherits?: string | null;
  // Exact Bambu Cloud base ID when known for a process or filament preset.
  inherits_id?: string | null;
}

export interface UnifiedPresetsBySlot {
  printer: UnifiedPreset[];
  process: UnifiedPreset[];
  filament: UnifiedPreset[];
}

export interface UnifiedPresetsResponse {
  // Priority order: local > orca_cloud > cloud > standard. No cross-tier
  // dedup — every tier surfaces its full list so the user can pick from
  // any source. The order drives auto-pick + visual group rendering only.
  orca_cloud: UnifiedPresetsBySlot;
  cloud: UnifiedPresetsBySlot;
  local: UnifiedPresetsBySlot;
  standard: UnifiedPresetsBySlot;
  cloud_status: SlicerCloudStatus;
  orca_cloud_status: SlicerCloudStatus;
}

// GET /slicer/loaded-filaments — the Slice dialog's two farm filters. Online
// means active, not archived and connected; a filament is the SPOOL a slot
// holds, never the profile the slot was advertised under.
export interface LoadedFilament {
  kind: 'ams' | 'external';
  material: string;
  // The filament id of the spool's family, when one is known.
  family_id: string | null;
  // The source states only a material: presets of the same type match it.
  by_material: boolean;
}

export interface OnlinePrinter {
  printer_id: number;
  // Normalised short model; `accepts` are the file models it takes besides its own.
  model: string | null;
  accepts: string[];
  nozzle_diameters: number[];
  filaments: LoadedFilament[];
}

// The presets that ARE one family, by the id each tier of /slicer/presets lists them under.
export interface FamilyPresetRefs {
  // A system family's name; a custom family's only from a ref this caller may
  // see, else null (spec slicing-setup r5 §8.4).
  name: string | null;
  // Exact ids only, per source (spec slicing-setup r5 §8.3).
  cloud: string[];
  orca_cloud: string[];
  local: string[];
  standard: string[];
  // Bambu Cloud bases that stand for this family alone; see presetIsOfFamily.
  cloud_aliases: string[];
}

// A printer of the farm that is not archived — online, paused, offline or in
// maintenance (spec slicing-setup D4). Nozzles unknown → [] (never assumed).
export interface FarmPrinter {
  printer_id: number;
  model: string | null;
  accepts: string[];
  nozzle_diameters: number[];
}

export interface LoadedFilamentsResponse {
  printers: OnlinePrinter[];
  families: Record<string, FamilyPresetRefs>;
  farm_printers: FarmPrinter[];
}

export interface SliceResponse {
  library_file_id: number;
  name: string;
  print_time_seconds: number;
  filament_used_g: number;
  filament_used_mm: number;
  used_embedded_settings: boolean;
  /**
   * Set when the slice could not be written to the source's external folder and
   * went to managed storage instead; names which reason. `null` on every normal
   * slice. Surfaced as a warning — a silent fallback is what made the original
   * bug impossible to see.
   */
  external_write_fallback?: string | null;
  /** Every file the slice made, in plate order, when it made one per plate; the fields above are the first one's. */
  library_file_ids?: number[] | null;
  /** The same slice was somebody else's file already: it stays outside the products its project is in. */
  not_joined?: boolean;
}

export interface SliceArchiveResponse {
  archive_id: number;
  name: string;
  print_time_seconds: number;
  filament_used_g: number;
  filament_used_mm: number;
  used_embedded_settings: boolean;
  /** As `library_file_ids`: every archive the slice made. */
  archive_ids?: number[] | null;
}

// Background slice-job lifecycle. POST /slice returns 202 + this shape;
// the frontend polls /slice-jobs/{id} until status is terminal.
export type SliceJobStatus = 'pending' | 'running' | 'completed' | 'failed';

export interface SliceJobEnqueueResponse {
  job_id: number;
  status: SliceJobStatus;
  status_url: string;
}

export interface SliceJobProgress {
  /** Stage label emitted by the slicer ("Generating G-code", "Slicing finished"). */
  stage: string;
  total_percent: number;
  plate_percent: number;
  /** 1-indexed plate position; 0 means "all plates" / final completion. */
  plate_index: number;
  plate_count: number;
  updated_at: number;
  /** The plate being sliced and the project's plates, when the server slices them one after another. */
  multi_plate_index?: number;
  multi_plate_count?: number;
}

export interface SliceJobState {
  job_id: number;
  status: SliceJobStatus;
  kind: 'library_file' | 'archive' | 'assembly';
  source_id: number;
  source_name: string;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  /** Live progress fed by the sidecar's --pipe channel; null until the
   *  slicer emits its first frame (early "Initializing" phase) or when the
   *  sidecar doesn't support progress. */
  progress: SliceJobProgress | null;
  result?: SliceResponse | SliceArchiveResponse;
  error_status?: number;
  error_detail?: string;
}

// ── "Assemble project": dense layout of library models into project 3MFs ──
export type AssemblyOrientation = 'as_is' | 'x+90' | 'x-90' | 'y+90' | 'y-90' | 'x180';
export type AssemblyRotationStep = -1 | 0 | 5 | 15 | 45 | 90 | 180;

export interface AssemblyPart {
  /** Required for a new assembly; absent on a re-layout (the stored order is used). */
  file_id?: number;
  quantity: number;
  /** As many copies as one plate takes, on a plate of its own. */
  fill: boolean;
  orientation: AssemblyOrientation;
  /** The part of the request's product this file is: its object is called as the product knows it. */
  part_id?: number;
}

/** One printer model the project is assembled for: its three presets and the nozzle. */
export type AssemblyProcessOverrides = {
  layer_height?: number;
  wall_loops?: number;
  top_shell_layers?: number;
  bottom_shell_layers?: number;
  top_shell_thickness?: number;
  bottom_shell_thickness?: number;
  sparse_infill_pattern?: string;
  sparse_infill_density?: number;
  brim_type?: string;
  brim_width?: number;
  enable_support?: boolean;
  support_type?: string;
  support_on_build_plate_only?: boolean;
  support_threshold_angle?: number;
  top_surface_pattern?: string;
  bottom_surface_pattern?: string;
  seam_position?: string;
};

export interface AssemblyTarget {
  process_overrides?: AssemblyProcessOverrides;
  printer_preset: PresetRef;
  process_preset: PresetRef;
  filament_preset: PresetRef;
  /** 1-based extruder the parts are printed with. */
  nozzle: number;
  bed_type?: BedType | null;
}

export interface AssemblyLayout {
  spacing: number;
  rotation_step: AssemblyRotationStep;
  centre: boolean;
  split_plates: boolean;
  long_search?: boolean;
  /** Absent in a file made before the setting: it was laid out without it. */
  straighten?: boolean;
}

export interface AssemblyRequest {
  parts: AssemblyPart[];
  targets: AssemblyTarget[];
  layout: AssemblyLayout;
  name: string;
  slicer?: 'orcaslicer' | 'bambu_studio';
  /** Assembled for an order: the product of its line, which the project joins. */
  product_id?: number;
}

export interface RelayoutRequest extends AssemblyRequest {
  trash_previous: boolean;
}

export interface AssemblyPrinterInfo {
  model: string | null;
  bed_size: [number, number];
  /** min_layer / max_layer: the layers the nozzle takes, by the preset; null – it does not say. */
  nozzles: {
    index: number;
    area: [number, number, number, number];
    max_height: number;
    diameter?: number | null;
    min_layer?: number | null;
    max_layer?: number | null;
  }[];
}

export interface AssemblyRecordResponse {
  set_id: string;
  base_name: string;
  parts: { name: string; quantity: number; fill: boolean; orientation: AssemblyOrientation }[];
  printer: { printer: PresetRef; process: PresetRef; filament: PresetRef; nozzle: number; model: string; bed_type?: string | null; process_overrides?: AssemblyProcessOverrides };
  layout: AssemblyLayout;
  plates: { plate: number; counts: Record<string, number>; fill: boolean }[];
  set_files: { id: number; filename: string }[];
}

export interface AssemblyRejectedPart {
  index: number;
  name: string;
  reason: string;
}

export interface AssemblyPrinterResult {
  label: string;
  model: string | null;
  status: 'ok' | 'failed' | 'partial';
  reason: string;
  detail: string;
  reason_args?: Record<string, string | number>;
  parts: AssemblyRejectedPart[];
  files: {
    library_file_id: number;
    name: string;
    plate: number | null;
    fallback_reason: string | null;
    /** Whether a project of an order joined the product; `failed` – it could not, for another reason. */
    product?: 'joined' | 'no_right' | 'gone' | 'failed';
  }[];
  plates: { plate: number; picture: string | null; counts: Record<string, number>; fill: boolean }[];
  fill_counts: Record<string, number>;
  fill_limited: number[];
}

export interface AssemblyJobResult {
  outcome: 'ok' | 'failed';
  reason: string;
  parts: AssemblyRejectedPart[];
  printers: AssemblyPrinterResult[];
  trashed: number[];
  /** Previous files on an external share: their rows are gone, the files themselves stay there. */
  removed: number[];
  kept: number[];
}

/** What the packing reports while an assembly job runs (`SliceJobState.progress` of kind `assembly`). */
export interface AssemblyProgress {
  stage: 'preparing' | 'waiting' | 'converting' | 'packing' | 'publishing';
  position?: number;
  /** While STEP sources are converted, before anything is packed: which file of how many. */
  convert?: number;
  convert_count?: number;
  printer_index?: number;
  printer_count?: number;
  placed?: number;
  total?: number;
  /** Set while a "fill a plate" part is being laid out: `total` is then only the packer's upper bound. */
  fill_part?: number | null;
  search_best_copies?: number;
  search_best_plates?: number;
  search_elapsed_ms?: number;
  search_attempt?: number;
  search_engine?: number;
}

export interface AssemblyJobState extends Omit<SliceJobState, 'result' | 'progress'> {
  finish_requested?: boolean;
  progress: AssemblyProgress | null;
  result?: AssemblyJobResult;
}

// ── Saved slice preset bundles ────────────────────────────────────────────
// A named, reusable bundle of the four slot picks from the Slice dialog
// (printer + process + filaments + bed), loaded in one click. Originally
// upstream's "Slicer Pipelines" (#1425); the dispatch/fanout half was dropped
// because AutoQueue already routes copies across a printer class.
export interface SlicerPipeline {
  id: number;
  name: string;
  description: string | null;
  printer_preset: PresetRef;
  process_preset: PresetRef;
  filament_presets: PresetRef[];
  bed_type: string | null;
  /** A side per filament (0 the plan decides, 1 / 2 the slicer's extruder); null – none saved. */
  filament_map?: (0 | 1 | 2)[] | null;
  created_by: number | null;
  created_at: string;
  updated_at: string;
}
export interface SlicerPipelineCreateRequest {
  name: string;
  description?: string | null;
  printer_preset: PresetRef;
  process_preset: PresetRef;
  filament_presets: PresetRef[];
  bed_type?: string | null;
  filament_map?: (0 | 1 | 2)[] | null;
}
export type SlicerPipelineUpdateRequest = Partial<SlicerPipelineCreateRequest>;
export interface SlicerPipelinesListResponse {
  pipelines: SlicerPipeline[];
}

export interface ImportResponse {
  success: boolean;
  imported: number;
  skipped: number;
  errors: string[];
}

export interface FieldOption {
  value: string;
  label: string;
}

export interface FieldDefinition {
  key: string;
  label: string;
  type: 'text' | 'number' | 'boolean' | 'select';
  category: string;
  description?: string;
  options?: FieldOption[];
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
}

export interface FieldDefinitionsResponse {
  version: string;
  description: string;
  fields: FieldDefinition[];
}

export interface CloudDevice {
  dev_id: string;
  name: string;
  dev_model_name: string | null;
  dev_product_name: string | null;
  online: boolean;
}

// Smart Plug types
// What a temperature-based auto-off waits for (upstream #3464).
export type SmartPlugTempSource = 'nozzle' | 'bed';

export interface SmartPlug {
  configured_secrets?: Record<string, boolean>;
  /** The saved row is one a write would refuse today (a type without the field it needs, a value
   * out of range). It is still listed, so it can be corrected; the server switches nothing on it. */
  needs_attention?: boolean;
  /** Why, as machine codes — see `smartPlugs.needsAttention.problems` in the locales. */
  problems?: string[];
  /** Whether this is the plug the printer card treats as that machine's power.
   * Decided by the backend so every surface that switches a printer agrees;
   * never re-derive it here. False for plugs with no printer. */
  is_main_plug?: boolean;
  id: number;
  name: string;
  plug_type: 'tasmota' | 'homeassistant' | 'mqtt' | 'rest' | 'zigbee';
  // Required for Zigbee, and addressed by IEEE rather than the short NWK
  // address: NWK is reassigned when a device rejoins, so a stored one would
  // eventually point at a different device.
  zigbee_ieee: string | null;
  ip_address: string | null;  // Required for Tasmota
  ha_entity_id: string | null;  // Required for Home Assistant (e.g., "switch.printer_plug", "script.turn_on_printer")
  // Home Assistant energy sensor entities (optional)
  ha_power_entity: string | null;
  ha_energy_today_entity: string | null;
  ha_energy_total_entity: string | null;
  // MQTT fields (required when plug_type="mqtt")
  // Legacy field - kept for backward compatibility
  mqtt_topic: string | null;  // Deprecated, use mqtt_power_topic
  mqtt_multiplier: number;  // Deprecated, use mqtt_power_multiplier
  // Power monitoring
  mqtt_power_topic: string | null;  // Topic for power data
  mqtt_power_path: string | null;  // e.g., "power_l1" or "data.power"
  mqtt_power_multiplier: number;  // Unit conversion for power
  // Energy monitoring
  mqtt_energy_topic: string | null;  // Topic for energy data
  mqtt_energy_path: string | null;  // e.g., "energy_l1"
  mqtt_energy_multiplier: number;  // Unit conversion for energy
  // State monitoring
  mqtt_state_topic: string | null;  // Topic for state data
  mqtt_state_path: string | null;  // e.g., "state_l1" for ON/OFF
  mqtt_state_on_value: string | null;  // What value means "ON" (e.g., "ON", "true", "1")
  // Lifetime energy source — only this figure may feed energy snapshots
  mqtt_energy_total_topic: string | null;
  mqtt_energy_total_path: string | null;
  mqtt_energy_total_multiplier: number;
  // Control — absent means monitor-only
  mqtt_command_topic: string | null;
  mqtt_command_on: string | null;
  mqtt_command_off: string | null;
  // REST/Webhook fields (required when plug_type="rest")
  rest_on_url: string | null;
  rest_on_body: string | null;
  rest_off_url: string | null;
  rest_off_body: string | null;
  rest_method: string | null;
  rest_headers: string | null;
  rest_status_url: string | null;
  rest_status_path: string | null;
  rest_status_on_value: string | null;
  rest_power_url: string | null;
  rest_power_path: string | null;
  rest_power_multiplier: number;
  rest_energy_url: string | null;
  rest_energy_path: string | null;
  rest_energy_multiplier: number;
  /** JSON path to the LIFETIME energy counter (kWh) — feeds energy snapshots + per-print energy. */
  rest_energy_total_path: string | null;
  rest_energy_total_multiplier: number;
  printer_id: number | null;
  /** False for accessory plugs (filter / light / dryer) sharing a printer. */
  controls_printer_power: boolean;
  enabled: boolean;
  auto_on: boolean;
  auto_off: boolean;
  auto_off_persistent: boolean;
  off_delay_mode: 'time' | 'temperature';
  off_delay_minutes: number;
  off_temp_threshold: number;
  // Upstream #3464: what temperature mode waits for, and the bed's own threshold.
  off_temp_source: SmartPlugTempSource;
  off_bed_temp_threshold: number;
  // #1349: auto-off after AMS drying. Independent of auto_off (print-finish).
  auto_off_after_drying: boolean;
  off_delay_after_drying_minutes: number;
  username: string | null;
  password: string | null;
  // Power alerts
  power_alert_enabled: boolean;
  power_alert_high: number | null;
  power_alert_low: number | null;
  power_alert_last_triggered: string | null;
  // Schedule
  schedule_enabled: boolean;
  schedule_on_time: string | null;
  schedule_off_time: string | null;
  // Visibility options
  show_in_switchbar: boolean;
  show_on_printer_card: boolean;  // For scripts: show on printer card
  // Meter watch (spec plug-meter-watchdog): how often an MQTT plug publishes its watts
  // (null = 300 s), the energy a flat counter must have missed before it is suspected (Wh,
  // null = 100), and whether the firmware may repeat watts after its relay opens (null = the
  // type's default: Zigbee yes).
  mqtt_expected_power_interval_seconds?: number | null;
  meter_min_expected_wh?: number | null;
  phantom_watts_risk?: boolean | null;
  // Status
  last_state: string | null;
  last_checked: string | null;
  auto_off_executed: boolean;  // True when auto-off was triggered after print
  created_at: string;
  updated_at: string;
}

// ---- Zigbee coordinator -----------------------------------------------------
// BamDude drives the radio itself; there is no Home Assistant or Zigbee2MQTT in
// this path. See backend/app/api/routes/zigbee.py.

export interface ZigbeeCoordinatorInfo {
  ieee: string;
  nwk: number;
  model: string | null;
  manufacturer: string | null;
  version: string | null;
}

export interface ZigbeeNetworkInfo {
  channel: number | null;
  pan_id: number | null;
}

export interface ZigbeeStatus {
  state: 'disabled' | 'starting' | 'up' | 'error';
  // The whole explanation of why the radio is not up ("port busy - Zigbee2MQTT
  // or Home Assistant is the most likely owner"). Render it verbatim; mapping it
  // to a friendlier string throws away the only thing that says what to do.
  reason: string | null;
  coordinator: ZigbeeCoordinatorInfo | null;
  network: ZigbeeNetworkInfo | null;
  // The address we used to run on, when the dongle answering now is a different
  // one. A dongle carries its network with it, so a swapped stick comes up
  // perfectly healthy with none of the paired devices on it — indistinguishable
  // from a BamDude fault unless we name it. `null` means nothing to say.
  radio_changed: string | null;
}

export interface ZigbeeDevice {
  ieee: string;
  nwk: number | null;
  manufacturer: string | null;
  model: string | null;
  /** What BamDude can do with it. The set is closed: plugs and sensors, and
   *  anything else is removed from the network rather than listed. */
  kind: 'coordinator' | 'plug' | 'sensor' | 'unsupported';
  /** Which quantities a sensor reports. Empty for a plug -- a relay with a
   *  temperature cluster is still a relay, and the backend says so. */
  measurements: string[];
  /** The hardware's own name, recorded when it paired. Null until the row
   *  exists. NOT the name an operator gives the plug or sensor. */
  name: string | null;
  /** Whether a plug or sensor row already points at this device. Computed from
   *  those tables, so it covers sensors too -- checking the plug list alone
   *  reported every adopted sensor as free. */
  adopted: boolean;
  /** Kept beside `kind` because the plug picker filters on it. */
  is_coordinator: boolean;
  is_plug: boolean;
  has_metering: boolean;
  has_electrical_measurement: boolean;
}

export interface SensorMeasurement {
  value: number | null;
  unit: string;
  last_report_at: string | null;
  /** Older than its own window. NOT an error: a battery sensor with a 900 s
   *  max interval is legitimately silent for a quarter of an hour. */
  stale: boolean;
  /** Read but not shown in this stage -- the settings dialog's vocabulary. */
  reporting: string;
  verification: string;
}

export interface ZigbeeSensor {
  id: number;
  name: string;
  /** Legacy scalar projection for a single room binding. */
  location: PrinterLocation | null;
  /** Legacy scalar projection for a single printer binding. */
  printer_id: number | null;
  printer_name: string | null;
  bindings?: ZigbeeSensorBinding[];
  /** Context-local display order after a binding has been selected. */
  binding_sort_order?: number;
  ieee: string;
  nwk: number | null;
  manufacturer: string | null;
  model: string | null;
  power: 'battery' | 'mains' | null;
  quirk_applied: boolean | null;
  /** On the mesh but silent past the point where we still vouch for it. */
  unreachable: boolean;
  /** On the mesh at all. False for a downed radio, a flat cell, a device
   *  carried out of range -- the row, its name and its place survive. */
  present: boolean;
  measurements: Record<string, SensorMeasurement>;
}

export interface ZigbeeSensorBinding {
  id: number;
  sensor_id: number;
  printer_id: number | null;
  printer_name: string | null;
  printer_location_id: number | null;
  location: PrinterLocation | null;
  storage_location_id: number | null;
  storage_location_name: string | null;
  display_name: string | null;
  visible: boolean;
  sort_order: number;
  notify_enabled: boolean;
}

export type ZigbeeSensorBindingInput = Pick<ZigbeeSensorBinding,
  'printer_id' | 'printer_location_id' | 'storage_location_id' | 'display_name' | 'visible' | 'sort_order' | 'notify_enabled'>;

export interface DeviceSettingsTarget {
  min_interval: number;
  max_interval: number;
  reportable_change: number;
}

export interface DeviceSettings {
  ieee: string;
  kind: string;
  name: string | null;
  adopted: boolean;
  /** Which of the three fields this target allows. A relay allows one. */
  editable: Record<string, string[]>;
  /** What the "change by" number is measured in. Empty for a relay. */
  units: Record<string, string>;
  desired: Record<string, DeviceSettingsTarget>;
  applied: Record<string, AppliedEntry>;
  poll_seconds: number;
  /** False for a device that sleeps between reports. */
  poll_supported: boolean;
  stale_after_seconds: number;
}

export interface PlugPowerPoint {
  recorded_at: string;
  /** Null where nothing was recorded in this bucket. Draws as a gap: a flat
   *  line and a lost connection must not look alike. */
  power: number | null;
}

export interface PlugPowerHistory {
  points: PlugPowerPoint[];
  /** How wide each bucket is. A point is the AVERAGE over this many seconds,
   *  not an instant, and the tooltip has to say so. */
  bucket_seconds: number;
  /** Over the readings, not the buckets -- this is where the peak survives the
   *  averaging the line does. */
  min_power: number | null;
  avg_power: number | null;
  max_power: number | null;
}

export interface SensorThreshold {
  kind: string;
  min_value: number | null;
  max_value: number | null;
  deadband: number;
  enabled: boolean;
  /** Read-only: what the last evaluation decided. `ok` / `above` / `below`. */
  state: string;
  unit: string;
}

/** What a write carries. `state` and `unit` are the backend's to say. */
export type SensorThresholdInput = Omit<SensorThreshold, 'state' | 'unit'>;
export type BindingThreshold = Omit<SensorThreshold, 'unit'> & { custom: boolean };
export type BindingThresholdInput = Omit<BindingThreshold, 'state'>;

export interface SensorHistoryPoint {
  recorded_at: string;
  /** Never null. Unlike plug power, an empty bucket is simply not sent: a
   *  sensor is silent on a schedule, not for want of an event. */
  value: number;
}

export interface SensorHistory {
  points: SensorHistoryPoint[];
  /** How wide each bucket is. A point is the AVERAGE over this many seconds,
   *  not an instant, and the tooltip has to say so. */
  bucket_seconds: number;
  /** Over the readings, not the buckets -- this is where the peak survives the
   *  averaging the line does. */
  min_value: number | null;
  avg_value: number | null;
  max_value: number | null;
}

export interface ZigbeePort {
  device: string;
  description: string;
  hwid: string;
}

export interface SmartPlugCreate {
  secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>;
  name: string;
  plug_type?: 'tasmota' | 'homeassistant' | 'mqtt' | 'rest' | 'zigbee';
  zigbee_ieee?: string | null;  // Required for Zigbee
  ip_address?: string | null;  // Required for Tasmota
  ha_entity_id?: string | null;  // Required for Home Assistant
  // Home Assistant energy sensor entities (optional)
  ha_power_entity?: string | null;
  ha_energy_today_entity?: string | null;
  ha_energy_total_entity?: string | null;
  // MQTT fields (required when plug_type="mqtt")
  // Legacy fields - kept for backward compatibility
  mqtt_topic?: string | null;
  mqtt_multiplier?: number;
  // Power monitoring
  mqtt_power_topic?: string | null;
  mqtt_power_path?: string | null;
  mqtt_power_multiplier?: number;
  // Energy monitoring
  mqtt_energy_topic?: string | null;
  mqtt_energy_path?: string | null;
  mqtt_energy_multiplier?: number;
  // State monitoring
  mqtt_state_topic?: string | null;
  mqtt_state_path?: string | null;
  mqtt_state_on_value?: string | null;
  mqtt_energy_total_topic?: string | null;
  mqtt_energy_total_path?: string | null;
  mqtt_energy_total_multiplier?: number;
  mqtt_command_topic?: string | null;
  mqtt_command_on?: string | null;
  mqtt_command_off?: string | null;
  // REST fields
  rest_on_url?: string | null;
  rest_on_body?: string | null;
  rest_off_url?: string | null;
  rest_off_body?: string | null;
  rest_method?: string | null;
  rest_headers?: string | null;
  rest_status_url?: string | null;
  rest_status_path?: string | null;
  rest_status_on_value?: string | null;
  rest_power_url?: string | null;
  rest_power_path?: string | null;
  rest_power_multiplier?: number;
  rest_energy_url?: string | null;
  rest_energy_path?: string | null;
  rest_energy_multiplier?: number;
  rest_energy_total_path?: string | null;
  rest_energy_total_multiplier?: number;
  printer_id?: number | null;
  controls_printer_power?: boolean;
  enabled?: boolean;
  auto_on?: boolean;
  auto_off?: boolean;
  auto_off_persistent?: boolean;
  off_delay_mode?: 'time' | 'temperature';
  off_delay_minutes?: number;
  off_temp_threshold?: number;
  off_temp_source?: SmartPlugTempSource;
  off_bed_temp_threshold?: number;
  // #1349
  auto_off_after_drying?: boolean;
  off_delay_after_drying_minutes?: number;
  username?: string | null;
  password?: string | null;
  // Power alerts
  power_alert_enabled?: boolean;
  power_alert_high?: number | null;
  power_alert_low?: number | null;
  // Schedule
  schedule_enabled?: boolean;
  schedule_on_time?: string | null;
  schedule_off_time?: string | null;
  // Visibility options
  show_in_switchbar?: boolean;
  show_on_printer_card?: boolean;
  // Meter watch
  mqtt_expected_power_interval_seconds?: number | null;
  meter_min_expected_wh?: number | null;
  phantom_watts_risk?: boolean | null;
}

/** An active suspicion that a plug's lifetime counter stopped following its load. A
 *  suspicion, never a verdict about the device (spec plug-meter-watchdog W6). */
export interface MeterIncident {
  plug_id: number;
  opened_at: string;
  flat_since: string;
  flat_until: string;
  total_kwh: number;
  evidence: { integral_wh?: number; coverage?: number; samples?: number } | null;
}

export interface SmartPlugUpdate {
  secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>;
  name?: string;
  plug_type?: 'tasmota' | 'homeassistant' | 'mqtt' | 'rest' | 'zigbee';
  zigbee_ieee?: string | null;
  ip_address?: string | null;
  ha_entity_id?: string | null;
  // Home Assistant energy sensor entities (optional)
  ha_power_entity?: string | null;
  ha_energy_today_entity?: string | null;
  ha_energy_total_entity?: string | null;
  // MQTT fields (legacy)
  mqtt_topic?: string | null;
  mqtt_multiplier?: number;
  // MQTT power fields
  mqtt_power_topic?: string | null;
  mqtt_power_path?: string | null;
  mqtt_power_multiplier?: number;
  // MQTT energy fields
  mqtt_energy_topic?: string | null;
  mqtt_energy_path?: string | null;
  mqtt_energy_multiplier?: number;
  // MQTT state fields
  mqtt_state_topic?: string | null;
  mqtt_state_path?: string | null;
  mqtt_state_on_value?: string | null;
  mqtt_energy_total_topic?: string | null;
  mqtt_energy_total_path?: string | null;
  mqtt_energy_total_multiplier?: number;
  mqtt_command_topic?: string | null;
  mqtt_command_on?: string | null;
  mqtt_command_off?: string | null;
  // REST fields
  rest_on_url?: string | null;
  rest_on_body?: string | null;
  rest_off_url?: string | null;
  rest_off_body?: string | null;
  rest_method?: string | null;
  rest_headers?: string | null;
  rest_status_url?: string | null;
  rest_status_path?: string | null;
  rest_status_on_value?: string | null;
  rest_power_url?: string | null;
  rest_power_path?: string | null;
  rest_power_multiplier?: number;
  rest_energy_url?: string | null;
  rest_energy_path?: string | null;
  rest_energy_multiplier?: number;
  rest_energy_total_path?: string | null;
  rest_energy_total_multiplier?: number;
  printer_id?: number | null;
  controls_printer_power?: boolean;
  enabled?: boolean;
  auto_on?: boolean;
  auto_off?: boolean;
  auto_off_persistent?: boolean;
  off_delay_mode?: 'time' | 'temperature';
  off_delay_minutes?: number;
  off_temp_threshold?: number;
  off_temp_source?: SmartPlugTempSource;
  off_bed_temp_threshold?: number;
  // #1349
  auto_off_after_drying?: boolean;
  off_delay_after_drying_minutes?: number;
  username?: string | null;
  password?: string | null;
  // Power alerts
  power_alert_enabled?: boolean;
  power_alert_high?: number | null;
  power_alert_low?: number | null;
  // Schedule
  schedule_enabled?: boolean;
  schedule_on_time?: string | null;
  schedule_off_time?: string | null;
  // Visibility options
  show_in_switchbar?: boolean;
  show_on_printer_card?: boolean;
  // Meter watch
  mqtt_expected_power_interval_seconds?: number | null;
  meter_min_expected_wh?: number | null;
  phantom_watts_risk?: boolean | null;
}

// Home Assistant entity for smart plug selection
export interface HAEntity {
  entity_id: string;
  friendly_name: string;
  state: string | null;
  domain: string;  // "switch", "light", "input_boolean", "script"
}

// Home Assistant sensor entity for energy monitoring
export interface HASensorEntity {
  entity_id: string;
  friendly_name: string;
  state: string | null;
  unit_of_measurement: string | null;  // "W", "kW", "kWh", "Wh"
}

export interface HATestConnectionResult {
  success: boolean;
  message: string | null;
  /** Why the test failed, as a machine code — see `settings.haTestReasons` in the locales. */
  reason?: string | null;
  error: string | null;
}

// A Home Assistant entity bound to a printer for display on its card (#1148, #448).
// Read-only: unlike a SmartPlug there is nothing here to switch.
export interface PrinterHASensor {
  id: number;
  printer_id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class: string | null;  // HA's own class: "door", "temperature", ...
  unit: string | null;  // numeric sensors only
  // What counts as needing attention. Binary sensors use alert_state, numeric
  // ones the thresholds; all null means the sensor is display-only.
  alert_state: 'on' | 'off' | null;
  alert_above: number | null;
  alert_below: number | null;
  block_print: boolean;  // hold the printer's queue while alerting
  notify_on_alert: boolean;
  show_on_printer_card: boolean;
  sort_order: number;
  last_state: string | null;
  last_changed: string | null;
  last_checked: string | null;
  created_at: string;
  updated_at: string;
}

export interface PrinterHASensorReading {
  id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class: string | null;
  unit: string | null;
  state: string | null;  // null when unreadable or not yet polled
  value: number | null;  // numeric sensors only
  alerting: boolean;
  block_print: boolean;
  reachable: boolean;
  last_changed: string | null;
}

export interface PrinterHASensorManagementReading extends PrinterHASensorReading {
  printer_id: number;
  show_on_printer_card: boolean;
  observed_at: string | null;
  last_checked: string | null;
  fresh: boolean;
}

export interface HASensorManagementBatch<T> {
  configured: boolean;
  readings: T[];
}

export interface PrinterHASensorCreate {
  printer_id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class?: string | null;
  unit?: string | null;
  alert_state?: 'on' | 'off' | null;
  alert_above?: number | null;
  alert_below?: number | null;
  block_print?: boolean;
  notify_on_alert?: boolean;
  show_on_printer_card?: boolean;
  sort_order?: number;
}

export type PrinterHASensorUpdate = Partial<Omit<PrinterHASensorCreate, 'printer_id'>>;

export interface LocationHASensor {
  id: number;
  location_id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class: string | null;
  unit: string | null;
  alert_state: 'on' | 'off' | null;
  alert_above: number | null;
  alert_below: number | null;
  notify_on_alert: boolean;
  show_on_card: boolean;
  sort_order: number;
  last_state: string | null;
  last_changed: string | null;
  last_checked: string | null;
  created_at: string;
  updated_at: string;
}

export interface LocationHASensorReading {
  id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class: string | null;
  unit: string | null;
  state: string | null;
  value: number | null;
  alerting: boolean;
  reachable: boolean;
  alert_state: string | null;
  alert_above: number | null;
  alert_below: number | null;
  last_changed: string | null;
  show_on_card: boolean;
}

export interface LocationHASensorManagementReading extends LocationHASensorReading {
  location_id: number;
  observed_at: string | null;
  last_checked: string | null;
  fresh: boolean;
}

export interface HASensorHistoryPoint {
  id: number;
  revision: number;
  entity_id: string;
  kind: 'binary' | 'numeric';
  unit: string | null;
  state: string;
  value: number | null;
  observed_at: string;
}

export interface LocationSensorPrimary {
  location_id: number;
  category: 'temperature' | 'humidity' | 'battery';
  source: 'ha' | 'zigbee';
  binding_id: number;
}

export interface LocationHASensorCreate {
  location_id: number;
  name: string;
  entity_id: string;
  kind: 'binary' | 'numeric';
  device_class?: string | null;
  unit?: string | null;
  alert_state?: 'on' | 'off' | null;
  alert_above?: number | null;
  alert_below?: number | null;
  notify_on_alert?: boolean;
  show_on_card?: boolean;
  sort_order?: number;
}

export type LocationHASensorUpdate = Partial<Omit<LocationHASensorCreate, 'location_id'>>;

// An entity offered by the binding picker.
export interface HADisplayEntity {
  entity_id: string;
  friendly_name: string;
  state: string | null;
  domain: string;  // "binary_sensor" | "sensor"
  device_class: string | null;
  unit_of_measurement: string | null;
}

export interface SmartPlugEnergy {
  power: number | null;  // Current watts
  voltage: number | null;  // Volts
  current: number | null;  // Amps
  today: number | null;  // kWh used today
  yesterday: number | null;  // kWh used yesterday
  total: number | null;  // Total kWh
  factor: number | null;  // Power factor (0-1)
  apparent_power: number | null;  // VA
  reactive_power: number | null;  // VAr
}

export interface SmartPlugStatus {
  state: string | null;
  reachable: boolean;
  device_name: string | null;
  energy: SmartPlugEnergy | null;
}

export interface SmartPlugTestResult {
  success: boolean;
  state: string | null;
  device_name: string | null;
}

// Tasmota Discovery types
export interface TasmotaScanStatus {
  running: boolean;
  scanned: number;
  total: number;
}

export interface DiscoveredTasmotaDevice {
  ip_address: string;
  name: string;
  module: number | null;
  state: string | null;
  discovered_at: string | null;
}

/** Tri-state print-calibration mode (off / auto / on). The API also accepts a
 *  legacy bool on input (True->'on', False->'off') and always returns the
 *  string form. 'auto' is only offered on models whose firmware supports it. */
export type CalibrationMode = 'off' | 'auto' | 'on';

/** Whether a queued job owns a local copy of the bytes it prints (m173).
 *  `ready` — the copy is there and verified, so the job no longer depends on the
 *  share, the library row or the archive it came from; `preparing` — being
 *  captured right now; `legacy` — no copy yet, it still depends on its original
 *  source; `broken` — a copy was taken and no longer answers for it; `exempt` —
 *  an external print or a calibration job, which never had a source to copy. */
export type QueueSourceStorage = 'ready' | 'preparing' | 'legacy' | 'broken' | 'exempt';

// Print Queue types
/** The tray a queue row's slot takes – pinned, or as sent – as the printer's feed shows it (null: not known). */
export interface QueueRowTray {
  label: string;
  type: string | null;
  color: string | null;
  /** The tray holds a material the file's filament cannot be printed with (routing's rule). */
  mismatch: boolean;
  /** The printer reports this kind of input and no filament type in this tray. */
  empty: boolean;
  /** For such a tray: the AMS Backup trays of a fitting material that may feed it (candidates, not routing's pick). */
  backups: string[];
  /** On a mismatch, the material routing asks this filament's channel for (an override's, if one asks). */
  wanted: string | null;
}

export interface QueueRowFilament {
  type: string | null;
  color: string | null;
  /** Only for a slot whose tray is decided: a pin, or the dispatch's plan. */
  tray?: QueueRowTray;
}

export interface PrintQueueItem {
  /** Waiting, and its own copy is not its file's current bytes. */
  on_previous_version?: boolean;
  auto_eject?: boolean;
  auto_eject_settings?: AutoEjectSettings;
  filament_routing?: FilamentRoutingSnapshot | null;
  id: number;
  queue_id: number;
  printer_id?: number | null;  // Convenience - resolved from queue
  project_id?: number | null;
  /** Pass 2: which line of the order this job counts against. Carried queue →
   *  dispatcher → archive; NULL means the job is bound to the order but to no
   *  line of it. */
  project_line_id?: number | null;
  /** The order's name, so a surface can say where the row is filed without a
   *  second request (the copy-queue dialog). Null under no order. */
  project_name?: string | null;
  /** Whether that order is open — a clone keeps it only then (WS-13 E13 R11). */
  project_status?: string | null;
  waiting_reason: string | null;
  waiting_reason_code?: string | null;
  /** «Print anyway» was said past a short spool (G02 N12). */
  skip_filament_check?: boolean;
  archive_id: number | null;
  library_file_id: number | null;
  position: number;
  /** Who put this row here. 'direct' and 'external' rows are claims a running
   *  print holds, not work anybody scheduled — they raise no queue events. */
  origin: 'queue' | 'direct' | 'external';
  /** Every row the add call created, in creation order — a quantity becomes
   *  rows, not a column. Only the add response carries it; a listing leaves it
   *  null, because there the question does not arise. */
  created_item_ids?: number[] | null;
  scheduled_time: string | null;
  auto_off_after: boolean;
  manual_start: boolean;
  require_previous_success: boolean;
  /** The person's own label, such as an order number (m309). */
  label?: string | null;
  ams_mapping: number[] | null;
  /** Which rack position each filament group prints from, on a nozzle-rack
   *  machine (upstream #1784): `{ [group_id]: 1-based position }`. Re-checked
   *  against the live rack at dispatch; omit to have the dispatcher assign them. */
  nozzle_rack_choice?: Record<number, number> | null;
  plate_id: number | null;
  // Print options — tri-state calibration (off/auto/on)
  bed_levelling: CalibrationMode;
  flow_cali: CalibrationMode;
  layer_inspect: boolean;
  timelapse: boolean;
  /** Which medium records it — `null`/absent leaves it to the printer. */
  timelapse_storage?: TimelapseStorage | null;
  use_ams: boolean;
  nozzle_offset_cali: CalibrationMode;
  mesh_mode_fast_check: boolean;
  execute_swap_macros: boolean;
  swap_macro_events: string[] | null;
  selected_macro_ids: number[] | null;
  /** Auto-Print G-code Injection (#422). When true, dispatch resolves the per-model
      gcode_snippets server setting and splices snippets into the plate gcode at
      `; MACHINE_START_GCODE_END` (start) and `; EXECUTABLE_BLOCK_END` (end) before FTP upload. */
  gcode_injection: boolean;
  /** Per-item preheat / heat-soak override (#1468). 'inherit' uses the global
      preheat_enabled setting; 'on' / 'off' force the per-print decision. */
  preheat_override: 'inherit' | 'on' | 'off';
  /** Explicit chamber target (°C) that bypasses the per-filament derivation; null derives (#1468). */
  preheat_chamber_target_override: number | null;
  status: 'pending' | 'printing' | 'completed' | 'failed' | 'skipped' | 'cancelled';
  started_at: string | null;
  completed_at: string | null;
  error_message: string | null;
  // The closed class of a failed row (a ``failure_reasons`` key, m208); ``error_message`` is its
  // detail. Absent or null on rows failed before m208.
  error_code?: string | null;
  created_at: string;
  returned_receipt_identity?: string | null;
  return_ordinal?: number | null;
  return_kind?: 'failed_print' | 'unsent' | null;
  returned_auto_item_id?: number | null;
  return_refusal_code?: string | null;
  batch_id?: string | null;
  /** Whether this job owns a local copy of the bytes it prints (m173). */
  source_storage?: QueueSourceStorage;
  /** Size of that copy, where known. */
  source_size_bytes?: number | null;
  /**
   * Whether `getQueueItemSourceThumbnail(id)` has a picture for this row: the
   * render of the job's own plate inside the bytes it captured (m173, spec §4).
   *
   * ⚠️ A boolean, unlike the two `*_thumbnail` fields below, which are server
   * DISK PATHS — they say a picture exists and the id says where to ask for it.
   * A job whose original rows are gone has no such id, which is exactly why it
   * needs this. `false` means draw the empty state; never ask and never guess.
   */
  source_thumbnail?: boolean;
  archive_name?: string | null;
  archive_thumbnail?: string | null;
  /** The printer's plate gate waits on this row: the answer is on the printer card, and Retry refuses it. */
  plate_answer_required?: boolean;
  library_file_name?: string | null;
  library_file_thumbnail?: string | null;
  printer_name?: string | null;
  print_time_seconds?: number | null;
  filament_used_grams?: number | null;
  filament_type?: string | null;
  filament_color?: string | null;
  /** Each filament the row's plate uses, material and colour together (#3742); null when unknown. */
  filaments?: QueueRowFilament[] | null;
  sliced_for_model?: string | null;
  bed_type?: string | null; // Build plate type for this item/plate (#1281)
  created_by_id?: number | null;
  created_by_username?: string | null;
  // Virtual-item markers set by the backend for external / direct-dispatch
  // prints that have no DB row.  Real queue items leave these at
  // is_virtual=false / source=null.
  is_virtual?: boolean;
  source?: 'external' | 'bamdude_direct' | 'bamdude_queue' | null;
}

export interface StaggerSlotInfo {
  printer_id: number;
  printer_name: string;
  started_at: number;
  temp_reached_at: number | null;
  state: 'heating' | 'interval_wait';
  seconds_to_free: number;
  interval_seconds: number;
  /** No picked tag / location — counts in every group, because its phase is unknown. */
  wildcard: boolean;
  /** What it adds to THIS group while it heats, cut to the group's cap. */
  load: number;
}

/** A printer standing in line for room; the smaller `order` goes first, in every group alike. */
export interface StaggerWaiting {
  printer_id: number;
  printer_name: string;
  load: number;
  order: number;
}

export interface StaggerGroup {
  tag_id: number | null;
  location_id: number | null;
  /** "Фаза 1 · Цех 2"; null for the single global group when nothing is split. */
  label: string | null;
  /** The tag's own colour when the group is one tag; null otherwise. */
  color: string | null;
  /** The cap THIS group starts under — the global number unless a per-tag or per-location override lowers it. */
  cap: number;
  occupied: number;
  free_slots: number;
  next_free_in_seconds: number | null;
  slots: StaggerSlotInfo[];
  /** Longest first, narrowed to the printers this reader may see. */
  waiting: StaggerWaiting[];
}

export interface StaggerState {
  enabled: boolean;
  concurrent: number;
  interval_minutes: number;
  wait_for_bed: boolean;
  split: { by_tags: boolean; by_location: boolean };
  /** Some printer weighs other than 1: `cap` and `occupied` are then loads, not a count of printers. */
  loads_uneven: boolean;
  groups: StaggerGroup[];
}

// ---- farm forecast (spec 2026-09-06) ----

/** One machine's «free at» — the running head, its queue, and the staged work the simulation dealt to it. */
export interface PrinterForecast {
  printer_id: number;
  free_at: string | null;
  free_seconds: number;
  /** This machine's own rows without an estimate — why its number can read 0 while it is busy. */
  unknown_prints: number;
}
export interface FarmForecast {
  free_at: string | null;
  free_seconds: number;
  /** Rows in the queues with no estimate — why «free at» can read 0m while printers are busy. */
  unknown_prints: number;
  /** Every non-archived printer — what the «free at» sorts of the printers and queue pages order by. */
  printers: PrinterForecast[];
}
/** One print on a printer's lane of the queue timeline — the router replayed on a farm that never waits. */
export interface QueueTimelineBar {
  printer_id: number;
  start: string;
  print_start: string;
  /** null: no estimate — the lane's future is unknown from `start`. */
  finish: string | null;
  queue_item_id: number | null;
  auto_item_id: number | null;
  running: boolean;
  /** false: the forecast cannot vouch for the moment — drawn as its guess. */
  exact: boolean;
}
export type QueueTimelineUndrawnState = 'later' | 'unknown' | 'unplaced' | 'halted' | 'elsewhere';
export interface QueueTimelineUndrawn {
  state: QueueTimelineUndrawnState;
  printer_id: number | null;
  queue_item_id: number | null;
  auto_item_id: number | null;
}
export interface QueueTimeline {
  now: string;
  horizon_seconds: number;
  assumptions: string[];
  bars: QueueTimelineBar[];
  undrawn: QueueTimelineUndrawn[];
  too_large: boolean;
}
export interface RowForecast { plate_id: number; proposed_split: Record<number, number> | null }
export interface LineForecast {
  line_id: number;
  now_eta: string | null; now_seconds: number | null;
  after_eta: string | null; after_seconds: number | null;
  unknown_prints: number; unroutable_prints: number;
  /** True only when this ETA covers every print in this line. */
  eta_complete: boolean;
  rows: RowForecast[];
}
export interface OrderForecast {
  project_id: number;
  now_eta: string | null; now_seconds: number | null;
  after_eta: string | null; after_seconds: number | null;
  /** Σ estimates of the plan's prints; null when no print has one; 0 when nothing is left to plan. */
  machine_seconds: number | null;
  unknown_prints: number; unroutable_prints: number;
  /** True only when this ETA covers every print in this order. */
  eta_complete: boolean;
  /** Active orders ranked ahead (priority → due → age). */
  ahead_count: number;
  /** What the simulation does not model: `stagger` | `plate_clear` | `drying` | `prep`. */
  assumptions: string[];
  /** WS-13 E1 OR5 — why the PRODUCTION estimate is not whole, in the server's order;
   *  empty = whole. Apart from `eta_complete`, which describes the simulation. */
  incomplete_reasons: EstimateReason[];
  /** WS-13 E1 OR4 — the forecast lands after the due day (the deadlines view's own rule). */
  late: boolean;
}
/** WS-13 E1 OR6 — one printer model's share of an order's plan. */
export interface ModelHours {
  model: string | null;
  prints: number;
  /** null as soon as one of the model's rows has no estimate — never a partial sum. */
  seconds: number | null;
  /** Machines of that model the farm lets take new work. */
  accepting_printers: number;
}
export interface OrderForecastDetail extends OrderForecast {
  lines: LineForecast[];
  by_model: ModelHours[];
}

export interface DraftEntry extends PlanEnqueueItem {
  line_token?: string | null;
  entry_id: string;
  target?: PlanEnqueueTarget;
  source_token?: string | null;
}
export interface DraftPreviewRequest {
  saved_revision?: number;
  comparison_epoch?: number;
  schema_version?: 1;
  client_revision: string;
  inputs_token?: string | null;
  entries: DraftEntry[];
}
export interface OrderPrinterResources {
  models: string[] | null;
  printer_ids: number[] | null;
  include_paused_queues?: boolean;
}
export interface OrderPrinterResourceState {
  resources: OrderPrinterResources;
  token: string;
  printers: { id: number; name: string; model: string | null; active: boolean; allowed: boolean }[];
}
export interface OrderResourceProposal {
  proposal_token: string;
  inputs_token: string;
  expected_revision: number;
  entries: WorkingEntry[];
  remove_printer_ids: number[];
  remove_auto_ids: number[];
  preserved_printer_ids: number[];
  preserved_auto_ids: number[];
  previous_draft_count: number;
  count: number;
  rows: { line_id: number; filename: string; printer_model: string | null; count: number }[];
}

export interface OrderPartRecount {
  token: string;
  box?: { held: number; book: number; reserved: number } | null;
  blocked: 'order_recount_closed' | 'order_recount_shared' | 'order_recount_received' | null;
  parts: { part_id: number; name: string; usable: number; protected: number; book: number; adjustment: number }[];
}

export interface WorkingEntry extends DraftEntry {
  manual: boolean;
  protected_count: number;
}
export interface WorkingPlan {
  inputs_changed?: boolean;
  saved_entries?: WorkingEntry[] | null;
  saved_machine_seconds?: number | null;
  schema_version: 1;
  revision: number;
  entries: WorkingEntry[];
  saved_revision: number;
  saved_at: string | null;
  saved_by: string | null;
  epoch: number;
  saved_epoch: number | null;
  active_operation: string | null;
  inputs_token: string;
  changed: boolean;
  issues: { entry_id: string; code: string; current_source_token?: string }[];
}
export interface PlanSubmission {
  created_count?: number;
  remaining_count?: number;
  can_execute?: boolean;
  can_cancel?: boolean;
  is_foreign?: boolean;
  error_entry_id?: string;
  operation_id: string;
  status: 'pending' | 'complete' | 'cancelled';
  created: { entry_id: string; count: number; queue_kind: string; queue_item_ids: number[] }[];
  remaining: { entry_id: string; count: number }[];
  error?: string;
  /** The server's sentence for a filament refusal (N52): it names the filament. */
  error_message?: string;
}
export interface PlanProposal {
  removed_issue_entry_count?: number;
  previous_count?: number;
  count?: number;
  proposal_token: string;
  inputs_token: string;
  entries: WorkingEntry[];
  previous_entries: WorkingEntry[];
}
export interface DraftWorkloadGroup {
  model?: string | null;
  line_id?: number | null;
  known_seconds: number;
  total_seconds: number | null;
  unknown_prints: number;
  prints: number;
}
export interface DraftPreview {
  client_revision: string;
  inputs_token: string;
  forecast: OrderForecastDetail | null;
  forecast_error: string | null;
  totals: PlanTotals;
  workload: DraftWorkloadGroup & { by_model: DraftWorkloadGroup[]; by_line: DraftWorkloadGroup[] };
  /** `name` – the part as its order line knows it; `reason` – why no candidate plate makes it
   *  (`no_plate`, `needs_slicing`, `material_mismatch`, `printer_resources`), else null. */
  coverage: { line_id: number; part_id: number; required: number; planned: number; missing: number; surplus: number; name: string; reason: string | null }[];
  coverage_complete: boolean;
  issues: { entry_id: string; code: string }[];
  order_ready_at: string | null;
  comparison: { status: string; machine_seconds_delta?: number | null; now_seconds_delta?: number | null; after_seconds_delta?: number | null; coverage_changed?: boolean };
}
/** Why an estimate is not whole (WS-13 E1 OR5a / ES3): a code of the server's closed
 *  lists (`utils/estimateReasons.ts`) and its count — null where a count means nothing. */
export interface EstimateReason {
  code: string;
  count: number | null;
}
export interface ForecastBatch { farm: FarmForecast; orders: OrderForecast[] }

// ---- filament needs (spec 2026-09-07) ----
export interface NeedRow {
  material: string;
  colour: string | null;
  need_g: number;
  have_g: number | null; have_type_g: number | null; short_g: number | null;
  unknown_prints: number;
}
export interface FarmRow extends NeedRow { orders_count: number }
export interface OrderNeeds { project_id: number; rows: NeedRow[]; unknown_prints: number; stock_unavailable: boolean; assumptions: string[] }
export interface FarmNeeds { rows: FarmRow[]; orders_count: number; unknown_prints: number; stock_unavailable: boolean; assumptions: string[] }

export interface PrintQueueItemCreate {
  /** Remove the library file once this job has started printing (#3880); needs the library's delete right. */
  cleanup_library_after_dispatch?: boolean;
  feed_policy?: FeedPolicy;
  force_color_match?: boolean;
  allow_base_material_match?: boolean;
  filament_overrides?: AutoQueueFilamentOverride[];
  /** The operator pointed at these trays; without it `ams_mapping` is only the
   *  routing this dialog computed, and the job stays auto. */
  manual_mapping?: boolean;
  queue_id: number;  // Required - which printer's queue
  /** Put this new block before other pending work on the selected printer. */
  enqueue_position?: 'end' | 'next';
  archive_id?: number | null;
  library_file_id?: number | null;
  /** Existing queued row whose immutable managed source is reused. */
  source_queue_item_id?: number | null;
  scheduled_time?: string | null;
  auto_off_after?: boolean;
  manual_start?: boolean;
  require_previous_success?: boolean;
  /** Blank = none. */
  label?: string | null;
  ams_mapping?: number[] | null;
  /** Which rack position each filament group prints from, on a nozzle-rack
   *  machine (upstream #1784): `{ [group_id]: 1-based position }`. Re-checked
   *  against the live rack at dispatch; omit to have the dispatcher assign them. */
  nozzle_rack_choice?: Record<number, number> | null;
  plate_id?: number | null;
  bed_levelling?: CalibrationMode;
  flow_cali?: CalibrationMode;
  layer_inspect?: boolean;
  timelapse?: boolean;
  use_ams?: boolean;
  nozzle_offset_cali?: CalibrationMode;
  mesh_mode_fast_check?: boolean;
  execute_swap_macros?: boolean;
  swap_macro_events?: string[] | null;
  selected_macro_ids?: number[] | null;
  gcode_injection?: boolean;
  // Per-item preheat / heat-soak override (#1468)
  preheat_override?: 'inherit' | 'on' | 'off';
  preheat_chamber_target_override?: number | null;
  quantity?: number;
  // Project to associate the resulting archive with
  project_id?: number;
  // Pass 2: and which line of it the resulting print counts against.
  project_line_id?: number | null;
}

/** Source metadata for copying a saved queue row without reopening its original. */
export interface QueueCopySourceProfile {
  item_id: number;
  filename: string;
  sliced_for_model: string | null;
  swap_compatible: boolean;
  /** Is `swap_compatible` a declaration, or the unknown's False? Decode both with `decodeSwapFact`. */
  swap_compatibility_known: boolean;
  plates: PlateMetadata[];
  is_multi_plate: boolean;
}

export interface PrintQueueItemUpdate {
  remap_filament?: boolean;
  feed_policy?: FeedPolicy;
  force_color_match?: boolean;
  allow_base_material_match?: boolean;
  filament_overrides?: AutoQueueFilamentOverride[];
  /** Whether the saved job is hand-pinned. Sent on every edit: omitted, a stored
   *  pin survives; `false` releases it, `true` states one. */
  manual_mapping?: boolean;
  queue_id?: number | null;  // Move to different queue
  position?: number;
  scheduled_time?: string | null;
  auto_off_after?: boolean;
  manual_start?: boolean;
  require_previous_success?: boolean;
  /** Sent empty or null, it clears the label. */
  label?: string | null;
  ams_mapping?: number[];
  /** Which rack position each filament group prints from, on a nozzle-rack
   *  machine (upstream #1784): `{ [group_id]: 1-based position }`. Re-checked
   *  against the live rack at dispatch; omit to have the dispatcher assign them. */
  nozzle_rack_choice?: Record<number, number> | null;
  plate_id?: number | null;
  bed_levelling?: CalibrationMode;
  flow_cali?: CalibrationMode;
  layer_inspect?: boolean;
  timelapse?: boolean;
  use_ams?: boolean;
  nozzle_offset_cali?: CalibrationMode;
  mesh_mode_fast_check?: boolean;
  execute_swap_macros?: boolean;
  swap_macro_events?: string[] | null;
  selected_macro_ids?: number[] | null;
  gcode_injection?: boolean;
  // Per-item preheat / heat-soak override (#1468)
  preheat_override?: 'inherit' | 'on' | 'off';
  preheat_chamber_target_override?: number | null;
}

export interface QueueAutoTransferPreview {
  allowed: boolean; refusal?: string; token?: string; item_id?: number; display_name?: string;
  plate_id?: number | null; printer_name?: string; target_model?: string | null;
  target_location_id?: number | null; manual_start?: boolean; release_pins?: boolean;
  default_profile?: boolean; comparison_model?: string;
  option_changes?: { field: string; before: unknown; after: unknown }[];
  filament_changes?: (
    | { field: 'feed_policy' | 'force_color_match' | 'allow_base_material_match'; before: string | boolean | null; after: string | boolean }
    | { field: 'filament_override'; slot_id: number; before: AutoQueueFilamentOverride | null; after: AutoQueueFilamentOverride | null }
  )[];
}
export interface QueueAutoTransferApply {
  token: string; allow_automatic_start: boolean; allow_automatic_filament: boolean; accept_profile_changes: boolean;
}

export interface QueueStatusSummary {
  queues: { queue_id: number; printer_id: number; status: string; is_paused: boolean;
    effective_state: 'error' | 'paused' | 'printing' | 'idle' | 'unknown' }[];
  attention: 'none' | 'paused' | 'error';
}

export interface PrinterQueue {
  id: number;
  printer_id: number;
  printer_name?: string | null;
  printer_model?: string | null;
  printer_location?: PrinterLocation | null;
  /** The printer's tags, the same objects the printer itself lists. */
  printer_tags?: PrinterTag[];
  status: 'idle' | 'printing' | 'paused' | 'error';
  is_paused: boolean;
  auto_distribute_eligible: boolean;
  last_activity_at: string | null;
  current_item_id: number | null;
  pending_count: number;
  completed_count: number;
  failed_count: number;
  cancelled_count: number;
  skipped_count: number;
  total_count: number;
  /**
   * The printer's newest finished print failed and nobody acknowledged it: jobs set to run
   * «only after a successful previous print» are held for this printer — AutoQueue work included,
   * which waits with `previous_print_failed`. `POST /queues/{id}/acknowledge-failure` releases it.
   * Absent from an older server.
   */
  previous_print_failed?: boolean;
  /**
   * The printer's plate changer has no plate left, or a count the server could not book (upstream #3575): its own
   * queue waits and AutoQueue passes it over until a person refills it. The dispatch's own rule. Absent from an
   * older server.
   */
  plate_changer_empty?: boolean;
  /** The changer's capacity while the printer counts plates, else null: what a refill resets the count to. */
  plate_capacity?: number | null;
  created_at: string;
  updated_at: string;
}

export interface QueueSummaryGroup {
  queue_id: number;
  printer_id: number | null;
  pending_count: number;
  failed_count: number;
  skipped_count: number;
  cancelled_count: number;
}

export interface QueueSummary {
  pending_count: number;
  /** A missing group in a successful summary means zero rows for that queue. */
  groups: QueueSummaryGroup[];
}

export interface QueueIssuesPage {
  items: PrintQueueItem[];
  next_cursor: number | null;
}

/** What the waiting queues need a person for (upstream #3615, G02 N15): `GET /queue/todo`. */
export type QueueTodoKind =
  | 'filament_runout'
  | 'plate_clear'
  | 'plate_changer_empty'
  | 'no_card_no_internal'
  | 'card_unusable'
  | 'load_filament'
  | 'start_staged'
  | 'sensor_interlock'
  | 'power_on_failed';

export interface QueueTodoFilament {
  /** What the waiting reason asks for ("PLA", "PLA Basic"). */
  type: string;
  /** "#RRGGBB" or empty. */
  color: string;
  /** Saved with the job, else the colour catalogue's; empty when only the hex is known. */
  color_name: string;
  /** No spool in the inventory has any of it left (G02 N16). */
  no_stock: boolean;
  /** Loaded, but the spool holds less than the job needs («Loaded filament first»). */
  short: boolean;
  /** The tray of that spool, labelled by the server as the printer card names it. Empty across several printers. */
  short_trays: { slot: string; remaining_grams: number | null }[];
  required_grams: number | null;
  /** The AMS 3P slots it lies in, for a job that waits until a hand feeds it from there; else empty. */
  slots?: string;
}

export interface QueueTodoJob {
  /** A printer's own queue or the AutoQueue: two id sequences. */
  queue: 'printer' | 'auto';
  id: number;
  name: string;
  /** Whether the caller may start it now; only meaningful for a staged job. */
  can_start: boolean;
}

export interface QueueTodoEntry {
  kind: QueueTodoKind;
  jobs: QueueTodoJob[];
  filaments: QueueTodoFilament[];
  /** Where loading `filaments` lets an AutoQueue job start. */
  printers: { id: number; name: string }[];
  /** sensor_interlock: the sensors holding the printer; filament_runout: the printer's own message. */
  detail: string | null;
  /** plate_changer_empty: the count a refill resets the changer to. */
  plate_capacity: number | null;
}

export interface QueueTodoGroup {
  /** null: an AutoQueue group, «Any <model>». */
  printer_id: number | null;
  printer_name: string;
  target_model: string | null;
  target_location: string | null;
  entries: QueueTodoEntry[];
}

export interface QueueTodo {
  count: number;
  groups: QueueTodoGroup[];
}

export interface PrintQueueBulkUpdate {
  item_ids: number[];
  queue_id?: number | null;
  scheduled_time?: string | null;
  auto_off_after?: boolean;
  manual_start?: boolean;
  require_previous_success?: boolean;
  /** Sent empty or null, it clears every row's label. */
  label?: string | null;
  // Print options — tri-state calibration (off/auto/on)
  bed_levelling?: CalibrationMode;
  flow_cali?: CalibrationMode;
  layer_inspect?: boolean;
  timelapse?: boolean;
  use_ams?: boolean;
  nozzle_offset_cali?: CalibrationMode;
  mesh_mode_fast_check?: boolean;
  execute_swap_macros?: boolean;
  swap_macro_events?: string[] | null;
  selected_macro_ids?: number[] | null;
  gcode_injection?: boolean;
  // Per-item preheat / heat-soak override (#1468)
  preheat_override?: 'inherit' | 'on' | 'off';
  preheat_chamber_target_override?: number | null;
}

export interface PrintQueueBulkUpdateResponse {
  updated_count: number;
  skipped_count: number;
  message: string;
}

export interface PrintQueueBulkDeleteResponse {
  deleted_count: number;
  skipped_count: number;
  message: string;
}

export type FeedPolicy = 'auto' | 'ams_only' | 'external_only';
export interface FilamentRoutingSnapshot {
  version: number;
  mode: 'auto' | 'pinned';
  feed_policy: FeedPolicy;
  force_color_match: boolean;
  allow_base_material_match?: boolean;
  filament_overrides: AutoQueueFilamentOverride[];
  review_required?: boolean;
}
export interface PrinterRoutingTarget {
  printer_id: number;
  plate_id: number;
  ams_mapping?: number[];
  manual_mapping: boolean;
  remap_filament?: boolean;
}
export interface PrinterRoutingSourceCheck {
  source_id: number;
  kind: 'ams' | 'external';
  material: string;
  reported_material: string | null;
  profile: string | null;
  status: 'compatible' | 'incompatible' | 'unknown';
  color_matches: boolean;
  reason: { code: string; message: string } | null;
  /** A direct rack (H3C, P3C): the source as the server words it (`AMS-3H 5`, `Ext-3`); null elsewhere. */
  label?: string | null;
  /** A direct rack: the PrintTool (1-based) this source prints through. */
  print_tool?: number | null;
  /** A direct rack: why an automatic plan would not take it (`manual_feed`, `blocked_by_external`, `blocked_by_rack`). */
  feed_block?: string | null;
}
/** What the operator should know before a direct rack's plan prints — never a reason to wait. */
export interface RoutingNotice {
  code: string;
  message: string;
  params?: Record<string, unknown>;
}
export interface PrinterRoutingChannel {
  slot_id: number;
  material: string;
  profile: string | null;
  selected_source_id: number | null;
  status: 'compatible' | 'incompatible' | 'unknown' | null;
  reason: { code: string; message: string } | null;
  sources: PrinterRoutingSourceCheck[];
  omitted_sources: number;
  notices?: RoutingNotice[];
}
/** A filament the job's author may not print with (N52): final whatever the farm shows. */
export interface FilamentRefusal {
  code: string;
  message: string;
  params?: Record<string, unknown>;
}
export interface PrinterRoutingPreview {
  targets: {
    printer_id: number;
    plate_id: number;
    status: 'compatible' | 'incompatible' | 'unknown';
    mapping: number[] | null;
    reason: { code: string; message: string } | null;
    channels?: PrinterRoutingChannel[];
    dual_nozzle?: boolean;
    direct_rack?: boolean;
    notices?: RoutingNotice[];
    /** The plate against the asker's filament access, before any feed — no override. */
    filament_refusal?: FilamentRefusal | null;
    /** Trays of this printer the asker may not use: the slot picker disables them. */
    blocked_sources?: number[];
  }[];
}
export interface RoutingPreview {
  advisory_unavailable?: boolean;
  evaluated_at?: string;
  plates: {
    requested_plate_id: number;
    plate_id: number | null;
    status: 'ok' | 'unavailable';
    reason: { code: string; message: string } | null;
    /** The plate against the asker's filament access, before any feed — no override. */
    filament_refusal?: FilamentRefusal | null;
    model: string | null;
    target_model?: string | null;
    filaments: { slot_id: number; type: string; color: string | null; nozzle_id: number | null; used_grams: number }[];
    groups: { key: string; model: string; nozzles: number; ams: 'present' | 'absent' | 'unknown';
      total: number; compatible: number; unknown: number; incompatible: number; ready: number;
      reasons: { code: string; message: string; count: number }[] }[];
  }[];
}

// Auto Queue types — see backend/app/schemas/auto_queue.py
export interface AutoQueueFilamentOverride {
  slot_id: number;
  type?: string | null;
  color?: string | null;
  // Slicer spool identity ("GFA00" PLA Basic, "GFA01" Matte, "GFA06" Silk).
  // Only read alongside force_color_match, where it keeps Bambu's PLA variants
  // apart — they all report tray_type "PLA". Blank = no variant constraint.
  tray_info_idx?: string | null;
  force_color_match?: boolean;
  /** The name the colour was picked by ("Jade White", upstream #3590): what a waiting reason calls it. */
  color_name?: string | null;
}

/** One entry of the built-in inventory's stock (upstream #3590): type + colour, plus the variant where variants
 *  differ. `spool_count` counts active spools not known to be empty; `remaining_grams` leaves out unknown weights. */
export interface FilamentStockEntry {
  type: string;
  color: string;
  tray_info_idx: string;
  subtype: string;
  color_name: string;
  rgba: string | null;
  extra_colors: string | null;
  effect_type: string | null;
  spool_count: number;
  remaining_grams: number;
  /** Of `spool_count`, the spools of unknown weight: with any, `remaining_grams` is a lower bound. */
  unknown_weight_spools: number;
}

/** `GET /inventory/filament-stock`: the farm's setting, whether a built-in inventory exists (not in Spoolman
 *  mode), and the stock -- listed only with the setting on. */
export interface FilamentStock {
  enabled: boolean;
  inventory_available: boolean;
  filaments: FilamentStockEntry[];
}

export interface AutoQueueItem {
  /** Waiting, and its own copy is not its file's current bytes. */
  on_previous_version?: boolean;
  auto_eject?: boolean;
  auto_eject_settings?: AutoEjectSettings;
  feed_policy?: FeedPolicy;
  id: number;
  archive_id: number | null;
  library_file_id: number | null;
  project_id: number | null;
  project_line_id?: number | null;
  target_model: string | null;
  target_location: PrinterLocation | null;
  target_location_id: number | null;
  required_filament_types: string[] | null;
  filament_overrides: AutoQueueFilamentOverride[] | null;
  forced_filament_colors?: Record<string, string>;
  force_color_match: boolean;
  allow_base_material_match?: boolean;
  plate_id: number | null;
  position: number;
  scheduled_time: string | null;
  manual_start: boolean;
  auto_off_after: boolean;
  require_previous_success: boolean;
  /** The person's own label, such as an order number (m309). */
  label?: string | null;
  bed_levelling: CalibrationMode;
  flow_cali: CalibrationMode;
  layer_inspect: boolean;
  timelapse: boolean;
  /** Which medium records it — `null`/absent leaves it to the printer. */
  timelapse_storage?: TimelapseStorage | null;
  use_ams: boolean;
  mesh_mode_fast_check: boolean;
  execute_swap_macros: boolean;
  swap_macro_events: string[] | null;
  selected_macro_ids: number[] | null;
  status: 'pending' | 'assigned' | 'cancelled' | 'failed';
  waiting_reason: string | null;
  assigned_to_item_id: number | null;
  assigned_at: string | null;
  cancelled_at: string | null;
  print_time_seconds: number | null;
  been_jumped: boolean;
  batch_id: string | null;
  failed_return_count?: number;
  unsent_return_count?: number;
  unsent_return_printer?: string | null;
  return_refusal_code?: string | null;
  /** Whether this row owns a local copy of the bytes its work prints (m173).
   *  Never `exempt` — the external and calibration exceptions only ever reach a
   *  per-printer row. */
  source_storage?: QueueSourceStorage;
  /** Size of that copy, where known. */
  source_size_bytes?: number | null;
  /** m171: set when the rebalancer moved this row's work here from another model. */
  rebalanced_at?: string | null;
  rebalanced_from_model?: string | null;
  created_at: string;
  created_by_id: number | null;
  archive_name?: string | null;
  archive_thumbnail?: string | null;
  library_file_name?: string | null;
  library_file_thumbnail?: string | null;
  created_by_username?: string | null;
  assigned_printer_id?: number | null;
  assigned_printer_name?: string | null;
}

export interface AutoQueueStats {
  completed_count: number;
  failed_count: number;
  cancelled_count: number;
  total_count: number;
}

export interface AutoQueuePendingSummary {
  pending_count: number;
  /** Jobs stopped until Retry; not part of pending_count. */
  failed_count?: number;
}

export interface AutoQueueItemCreate {
  /** Remove the library file once this job has started printing (#3880); needs the library's delete right. */
  cleanup_library_after_dispatch?: boolean;
  feed_policy?: FeedPolicy;
  archive_id?: number | null;
  library_file_id?: number | null;
  project_id?: number | null;
  // Pass 2: which line of the order the resulting print counts against.
  project_line_id?: number | null;
  target_model?: string | null;
  target_location_id?: number | null;
  required_filament_types?: string[] | null;
  filament_overrides?: AutoQueueFilamentOverride[] | null;
  force_color_match?: boolean;
  allow_base_material_match?: boolean;
  plate_id?: number | null;
  plate_ids?: number[] | null;
  /** Runs wanted per plate, keyed by plate index. A plate left out takes
   *  ``quantity``. Only the auto-queue needs this — the per-printer route gets
   *  one request per plate and carries the count in each. */
  plate_quantities?: Record<number, number> | null;
  bed_levelling?: CalibrationMode;
  flow_cali?: CalibrationMode;
  layer_inspect?: boolean;
  timelapse?: boolean;
  use_ams?: boolean;
  mesh_mode_fast_check?: boolean;
  execute_swap_macros?: boolean;
  swap_macro_events?: string[] | null;
  selected_macro_ids?: number[] | null;
  scheduled_time?: string | null;
  manual_start?: boolean;
  auto_off_after?: boolean;
  require_previous_success?: boolean;
  /** Blank = none. */
  label?: string | null;
  quantity?: number;
}

export interface AutoQueueItemUpdate {
  feed_policy?: FeedPolicy;
  position?: number | null;
  target_model?: string | null;
  target_location_id?: number | null;
  required_filament_types?: string[] | null;
  filament_overrides?: AutoQueueFilamentOverride[] | null;
  force_color_match?: boolean | null;
  allow_base_material_match?: boolean | null;
  scheduled_time?: string | null;
  manual_start?: boolean | null;
  auto_off_after?: boolean | null;
  require_previous_success?: boolean | null;
  /** Sent empty or null, it clears the label. */
  label?: string | null;
  bed_levelling?: CalibrationMode | null;
  flow_cali?: CalibrationMode | null;
  layer_inspect?: boolean | null;
  timelapse?: boolean | null;
  use_ams?: boolean | null;
  mesh_mode_fast_check?: boolean | null;
  timelapse_storage?: TimelapseStorage | null;
  execute_swap_macros?: boolean | null;
  swap_macro_events?: string[] | null;
  selected_macro_ids?: number[] | null;
}

// MQTT Logging types
export interface MQTTLogEntry {
  timestamp: string;
  topic: string;
  direction: 'in' | 'out';
  // A line whose payload was not JSON comes back as the raw string rather than
  // being dropped — a half-written last line must not blank the view.
  payload: Record<string, unknown> | string;
}

export interface MQTTRecordingResponse {
  recording: boolean;
  size_bytes: number;
  entries: MQTTLogEntry[];
}

// K-Profile types
export interface KProfile {
  slot_id: number;
  extruder_id: number;
  nozzle_id: string;
  nozzle_diameter: string;
  filament_id: string;
  name: string;
  k_value: string;
  n_coef: string;
  ams_id: number;
  tray_id: number;
  setting_id: string | null;
  /** A direct rack: the hotend that measured the row (0x10 + dock), -1 elsewhere — provenance only. */
  nozzle_pos?: number;
  nozzle_sn?: string;
}

export interface KProfileCreate {
  slot_id?: number;  // Storage slot, 0 for new profiles
  extruder_id?: number;
  nozzle_id: string;
  nozzle_diameter: string;
  filament_id: string;
  name: string;
  k_value: string;
  n_coef?: string;
  ams_id?: number;
  tray_id?: number;
  setting_id?: string | null;
}

export interface KProfileDelete {
  slot_id: number;  // cali_idx - calibration index to delete
  extruder_id: number;
  nozzle_id: string;  // e.g., "HH00-0.4"
  nozzle_diameter: string;  // e.g., "0.4"
  filament_id: string;  // Bambu filament identifier
  setting_id?: string | null;  // Setting ID (for X1C series)
  nozzle_pos?: number | null;  // A direct rack's row: its hotend, as Studio sends it
  nozzle_sn?: string | null;
}

export interface KProfilesResponse {
  profiles: KProfile[];
  nozzle_diameter: string;
  // Maps each live cali_idx → our stable filament_calibration.id so notes
  // (keyed by fc_id since m065) survive printer reorders.
  fc_id_by_cali_idx?: Record<number, number>;
  // Whether the Standard / High Flow choice means anything on this printer
  // (#1748). BS's own gate for this dialog, from the mirrored per-model config
  // plus live MQTT flags. Not the nozzle count: P1S and X1C are single-nozzle
  // and this is false for them, while P2S is single-nozzle and it is true.
  supports_flow_type?: boolean;
  // A direct rack (H3C / P3C): its PrintTools — Studio's history tabs "All, 1..N"; 0 elsewhere.
  print_tool_count?: number;
}

export interface KProfileNotesResponse {
  notes: Record<number, string>;  // filament_calibration_id -> note
}

// Slot Preset Mapping
export interface SlotPresetMapping {
  ams_id: number;
  tray_id: number;
  preset_id: string;
  preset_name: string;
}


// Notification Provider types
export type ProviderType = 'callmebot' | 'ntfy' | 'pushover' | 'bark' | 'telegram' | 'email' | 'discord' | 'webhook' | 'homeassistant' | 'signal' | 'gotify' | 'notify';

export interface NotificationProvider {
  id: number;
  name: string;
  provider_type: ProviderType;
  enabled: boolean;
  config: Record<string, unknown>;
  secrets_configured?: Record<string, boolean>;
  destination_display?: Record<string, string>;
  // Print lifecycle events
  on_print_start: boolean;
  on_print_complete: boolean;
  on_print_failed: boolean;
  on_print_stopped: boolean;
  on_print_progress: boolean;
  on_print_missing_spool_assignment: boolean;
  on_print_paused: boolean;
  on_print_resumed: boolean;
  // Printer status events
  on_printer_offline: boolean;
  on_printer_error: boolean;
  on_ai_failure_detection: boolean;
  on_filament_low: boolean;
  on_filament_runout: boolean;
  on_filament_deficit: boolean;
  on_maintenance_due: boolean;
  // AMS environmental alarms (regular AMS)
  on_ams_humidity_high: boolean;
  on_ams_temperature_high: boolean;
  on_ams_drying_suspended: boolean;
  on_ams_drying_complete: boolean;
  // Scheduled drying
  on_scheduled_drying_started: boolean;
  on_scheduled_drying_completed: boolean;
  on_scheduled_drying_failed: boolean;
  // AMS-HT environmental alarms
  on_ams_ht_humidity_high: boolean;
  on_ams_ht_temperature_high: boolean;
  // Zigbee sensor alerts
  /** A reading left or returned to its limits. */
  on_sensor_threshold: boolean;
  /** A sensor stopped or resumed reporting. */
  on_sensor_silent: boolean;
  on_ha_sensor_alert: boolean;
  on_location_ha_sensor_alert: boolean;
  // Build plate detection
  on_plate_not_empty: boolean;
  on_plate_changer_empty: boolean;
  // Bed cooled
  on_bed_cooled: boolean;
  // First layer complete
  on_first_layer_complete: boolean;
  // A pause the slicer put into the print is coming up
  on_pause_coming_up: boolean;
  on_print_outcome_unchecked: boolean;
  on_external_app_message: boolean;
  on_drukarmy_take: boolean;
  // Print queue events
  on_queue_job_added: boolean;
  on_queue_job_started: boolean;
  on_queue_job_waiting: boolean;
  on_filament_out_of_stock: boolean;
  on_queue_job_skipped: boolean;
  on_queue_job_failed: boolean;
  on_queue_completed: boolean;
  on_printer_queue_completed: boolean;
  // Stock forecasting (scaffold, upstream #1184)
  on_stock_reorder_alert: boolean;
  on_stock_break_alert: boolean;
  // A spare part below its minimum (extended maintenance)
  on_spare_parts_low: boolean;
  // Progress-milestone duration floor (#28): null = inherit global
  progress_min_duration_minutes: number | null;
  // Quiet hours
  quiet_hours_enabled: boolean;
  quiet_hours_start: string | null;
  quiet_hours_end: string | null;
  // Whether camera frames are sent to this channel at all
  attach_photo: boolean;
  // The events it sends without that frame (upstream #2877); the photo events come from
  // `GET /notifications/events` (`ProviderEventInfo.photo`)
  photo_skip_events: string[];
  // Daily digest
  daily_digest_enabled: boolean;
  daily_digest_time: string | null;
  // Printer scope: null = all printers, [ids] = only those
  printer_ids: number[] | null;
  // Status tracking
  last_success: string | null;
  last_error: string | null;
  last_error_at: string | null;
  /** Whether an enabled telegram provider's bot takes commands; null for every other provider. */
  bot_state?: 'running' | 'connecting' | 'refused' | 'conflict' | null;
  bot_error?: string | null;
  /** A failure that is going on (`services/channel_failures.py`); all four are null when nothing is failing. */
  failing_since?: string | null;
  /** The last message that did not get through; null while only the bot itself fails. */
  failure_last_at?: string | null;
  failure_kind?: 'delivery' | 'bot_refused' | 'bot_silent' | 'integration_off' | null;
  failure_reason?: string | null;
  // Timestamps
  created_at: string;
  updated_at: string;
}

export interface NotificationProviderCreate {
  name: string;
  provider_type: ProviderType;
  enabled?: boolean;
  config: Record<string, unknown>;
  secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>;
  // Print lifecycle events
  on_print_start?: boolean;
  on_print_complete?: boolean;
  on_print_failed?: boolean;
  on_print_stopped?: boolean;
  on_print_progress?: boolean;
  on_print_missing_spool_assignment?: boolean;
  on_print_paused?: boolean;
  on_print_resumed?: boolean;
  // Printer status events
  on_printer_offline?: boolean;
  on_printer_error?: boolean;
  on_ai_failure_detection?: boolean;
  on_filament_low?: boolean;
  on_filament_runout?: boolean;
  on_filament_deficit?: boolean;
  on_maintenance_due?: boolean;
  // AMS environmental alarms (regular AMS)
  on_ams_humidity_high?: boolean;
  on_ams_temperature_high?: boolean;
  on_ams_drying_suspended?: boolean;
  on_ams_drying_complete?: boolean;
  // Scheduled drying
  on_scheduled_drying_started?: boolean;
  on_scheduled_drying_completed?: boolean;
  on_scheduled_drying_failed?: boolean;
  // AMS-HT environmental alarms
  on_ams_ht_humidity_high?: boolean;
  on_ams_ht_temperature_high?: boolean;
  // Zigbee sensor alerts
  /** A reading left or returned to its limits. */
  on_sensor_threshold?: boolean;
  /** A sensor stopped or resumed reporting. */
  on_sensor_silent?: boolean;
  on_ha_sensor_alert?: boolean;
  on_location_ha_sensor_alert?: boolean;
  // Build plate detection
  on_plate_not_empty?: boolean;
  on_plate_changer_empty?: boolean;
  // Bed cooled
  on_bed_cooled?: boolean;
  // First layer complete
  on_first_layer_complete?: boolean;
  on_pause_coming_up?: boolean;
  on_print_outcome_unchecked?: boolean;
  on_external_app_message?: boolean;
  on_drukarmy_take?: boolean;
  // Print queue events
  on_queue_job_added?: boolean;

  on_queue_job_started?: boolean;
  on_queue_job_waiting?: boolean;
  on_filament_out_of_stock?: boolean;
  on_queue_job_skipped?: boolean;
  on_queue_job_failed?: boolean;
  on_queue_completed?: boolean;
  on_printer_queue_completed?: boolean;
  // Stock forecasting (scaffold)
  on_stock_reorder_alert?: boolean;
  on_stock_break_alert?: boolean;
  on_spare_parts_low?: boolean;
  progress_min_duration_minutes?: number | null;
  // Quiet hours
  quiet_hours_enabled?: boolean;
  quiet_hours_start?: string | null;
  quiet_hours_end?: string | null;
  attach_photo?: boolean;
  photo_skip_events?: string[];
  // Daily digest
  daily_digest_enabled?: boolean;
  daily_digest_time?: string | null;
  // Printer scope: null = all printers, [ids] = only those
  printer_ids?: number[] | null;
}

export interface NotificationProviderUpdate {
  name?: string;
  provider_type?: ProviderType;
  enabled?: boolean;
  config?: Record<string, unknown>;
  secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>;
  // Print lifecycle events
  on_print_start?: boolean;
  on_print_complete?: boolean;
  on_print_failed?: boolean;
  on_print_stopped?: boolean;
  on_print_progress?: boolean;
  on_print_missing_spool_assignment?: boolean;
  on_print_paused?: boolean;
  on_print_resumed?: boolean;
  // Printer status events
  on_printer_offline?: boolean;
  on_printer_error?: boolean;
  on_ai_failure_detection?: boolean;
  on_filament_low?: boolean;
  on_filament_runout?: boolean;
  on_filament_deficit?: boolean;
  on_maintenance_due?: boolean;
  // AMS environmental alarms (regular AMS)
  on_ams_humidity_high?: boolean;
  on_ams_temperature_high?: boolean;
  on_ams_drying_suspended?: boolean;
  on_ams_drying_complete?: boolean;
  // Scheduled drying
  on_scheduled_drying_started?: boolean;
  on_scheduled_drying_completed?: boolean;
  on_scheduled_drying_failed?: boolean;
  // AMS-HT environmental alarms
  on_ams_ht_humidity_high?: boolean;
  on_ams_ht_temperature_high?: boolean;
  // Zigbee sensor alerts
  /** A reading left or returned to its limits. */
  on_sensor_threshold?: boolean;
  /** A sensor stopped or resumed reporting. */
  on_sensor_silent?: boolean;
  on_ha_sensor_alert?: boolean;
  on_location_ha_sensor_alert?: boolean;
  // Build plate detection
  on_plate_not_empty?: boolean;
  on_plate_changer_empty?: boolean;
  // Bed cooled
  on_bed_cooled?: boolean;
  // First layer complete
  on_first_layer_complete?: boolean;
  on_pause_coming_up?: boolean;
  on_print_outcome_unchecked?: boolean;
  on_external_app_message?: boolean;
  on_drukarmy_take?: boolean;
  // Print queue events
  on_queue_job_added?: boolean;

  on_queue_job_started?: boolean;
  on_queue_job_waiting?: boolean;
  on_filament_out_of_stock?: boolean;
  on_queue_job_skipped?: boolean;
  on_queue_job_failed?: boolean;
  on_queue_completed?: boolean;
  on_printer_queue_completed?: boolean;
  // Stock forecasting (scaffold)
  on_stock_reorder_alert?: boolean;
  on_stock_break_alert?: boolean;
  on_spare_parts_low?: boolean;
  progress_min_duration_minutes?: number | null;
  // Quiet hours
  quiet_hours_enabled?: boolean;
  quiet_hours_start?: string | null;
  quiet_hours_end?: string | null;
  attach_photo?: boolean;
  photo_skip_events?: string[];
  // Daily digest
  daily_digest_enabled?: boolean;
  daily_digest_time?: string | null;
  // Printer scope: null = all printers, [ids] = only those
  printer_ids?: number[] | null;
}

// Git Backup types
export type ScheduleType = 'hourly' | 'daily' | 'weekly';

export interface GitBackupConfig {
  approval_required: boolean;
  blocked_reason: string | null;
  last_successful_backup_at: string | null;
  last_backup_reason_code: string | null;
  api_base_url_private?: boolean;
  id: number;
  repository_url: string;
  has_token: boolean;
  branch: string;
  schedule_enabled: boolean;
  schedule_type: ScheduleType;
  backup_kprofiles: boolean;
  backup_cloud_profiles: boolean;
  backup_settings: boolean;
  backup_spools: boolean;
  backup_archives: boolean;
  enabled: boolean;
  provider: string;
  api_base_url: string | null;
  last_backup_at: string | null;
  last_backup_status: string | null;
  last_backup_message: string | null;
  last_backup_commit_sha: string | null;
  next_scheduled_run: string | null;
  created_at: string;
  updated_at: string;
}

export interface GitBackupConfigCreate {
  repository_url: string;
  access_token?: string;
  secret_actions?: Record<'access_token', 'keep' | 'clear' | 'replace'>;
  branch?: string;
  schedule_enabled?: boolean;
  schedule_type?: ScheduleType;
  backup_kprofiles?: boolean;
  backup_cloud_profiles?: boolean;
  backup_settings?: boolean;
  backup_spools?: boolean;
  backup_archives?: boolean;
  enabled?: boolean;
  provider?: string;
  api_base_url?: string | null;
}

export interface GitBackupLog {
  reason_code: string | null;
  scheduled_for: string | null;
  id: number;
  config_id: number;
  started_at: string;
  completed_at: string | null;
  status: string;
  trigger: string;
  commit_sha: string | null;
  files_changed: number;
  error_message: string | null;
}

export interface GitBackupStatus {
  approval_required: boolean;
  blocked_reason: string | null;
  last_successful_backup_at: string | null;
  last_backup_reason_code: string | null;
  configured: boolean;
  enabled: boolean;
  is_running: boolean;
  /** Separate from `is_running`: the two block different things. A running
   * backup only stops another backup; a running restore is rewriting the very
   * rows a backup would read. */
  restore_running: boolean;
  progress: string | null;
  last_backup_at: string | null;
  last_backup_status: string | null;
  next_scheduled_run: string | null;
}

export interface GitTestConnectionResponse {
  success: boolean;
  message: string;
  repo_name: string | null;
  permissions: Record<string, boolean> | null;
}

export interface GitBackupTriggerResponse {
  success: boolean;
  message: string;
  log_id: number | null;
  commit_sha: string | null;
  files_changed: number;
}

// Scheduled local backup (#884)
export interface LocalBackupStatus {
  enabled: boolean;
  schedule: 'hourly' | 'daily' | 'weekly';
  time: string;            // "HH:MM"
  retention: number;
  path: string;            // empty string = use default_path
  default_path: string;
  is_running: boolean;
  last_backup_at: string | null;
  last_status: 'success' | 'failed' | null;
  last_message: string | null;
  /** Why the last backup failed, for the card to say in its language; null after a success. */
  last_failure?: LocalBackupFailure | null;
  next_run: string | null;
  timezone: string;        // IANA zone the HH:MM picker is interpreted in (#1602)
}

export interface LocalBackupFile {
  filename: string;
  size: number;            // bytes
  created_at: string;
}

/** Result of probing the configured backup directory with a real write (#2544). */
export interface LocalBackupPathCheck {
  writable: boolean;
  path: string;
  /** Translation selector: ok | sandboxed | read_only | permission_denied | no_space | not_a_directory | missing | error */
  code: string;
  detail: string | null;
  /** Ready-to-paste fix (systemd drop-in / compose snippet). Rendered verbatim. */
  remedy: string | null;
  message: string;
  /** Writable, but not persistent — currently only 'container_ephemeral'. */
  warning: string | null;
}

/**
 * Why a local backup failed. `code` is a folder diagnosis (the path check's codes) or `backup_failed`; `detail` is
 * the error's own text (translated by the server when it is one of BamDude's sentences); `path` names the folder
 * when the folder was the reason.
 */
export interface LocalBackupFailure {
  code: string;
  detail: string;
  path: string | null;
}

export interface LocalBackupRunResponse {
  success: boolean;
  message: string;
  filename?: string;
  /** Another backup or a restore held the backup lock: nothing ran. */
  busy?: boolean;
  failure?: LocalBackupFailure;
}

export interface LocalBackupDeleteResponse {
  success: boolean;
  message: string;
}

export interface NotificationTestRequest {
  provider_type: ProviderType;
  config: Record<string, unknown>;
  provider_id?: number;
  secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>;
}

export interface NotificationTestResponse {
  success: boolean;
  message: string;
}

export interface BackgroundDispatchResponse {
  status: 'dispatched' | 'queued' | string;
  printer_id: number;
  archive_id?: number | null;
  filename: string;
  /** null when status='queued' (quantity > 1 route) — no direct dispatch happened. */
  dispatch_job_id: number | null;
  dispatch_position: number | null;
  batch_id?: string | null;
  queued_copies?: number;
}

// Notification Template types
export interface NotificationTemplate {
  id: number;
  event_type: string;
  name: string;
  title_template: string;
  body_template: string;
  is_default: boolean;
  created_at: string;
  updated_at: string;
}

export interface NotificationTemplateUpdate {
  title_template?: string;
  body_template?: string;
}

export interface EventVariablesResponse {
  event_type: string;
  event_name: string;
  variables: string[];
}

export interface TemplatePreviewRequest {
  event_type: string;
  title_template: string;
  body_template: string;
}

export interface TemplatePreviewResponse {
  title: string;
  body: string;
}

// Notification Log types
export interface NotificationLogEntry {
  id: number;
  provider_id: number;
  provider_name: string | null;
  provider_type: string | null;
  event_type: string;
  title: string;
  message: string;
  success: boolean;
  error_message: string | null;
  printer_id: number | null;
  printer_name: string | null;
  created_at: string;
}

export interface NotificationLogStats {
  total: number;
  success_count: number;
  failure_count: number;
  by_event_type: Record<string, number>;
  by_provider: Record<string, number>;
}

// Spoolman types
export interface SpoolmanStatus {
  enabled: boolean;
  connected: boolean;
  url: string | null;
  /** This Spoolman links tags to spools itself; the server asks it, never a version. */
  native_tags?: boolean;
}

export type SpoolmanTagConflictReason =
  | 'shared_extra_tag'
  | 'held_by_spool'
  | 'held_by_filament'
  | 'held_elsewhere';

export interface SpoolmanTagMigrationReport {
  dry_run: boolean;
  /** What the preview would link, or what the run linked. */
  moved: Array<{ spool_id: number; tag: string; format: string | null }>;
  already: number;
  slot_ids: number;
  archived: number;
  conflicts: Array<{
    spool_id: number;
    tag: string;
    reason: SpoolmanTagConflictReason;
    holder: number | null;
    holder_archived: boolean;
    holder_filament: number | null;
  }>;
  /** Links a run could not make; each is one spool's, and the run went on. */
  failed?: Array<{ spool_id: number; tag: string; reason: 'spool_gone' | 'refused' | 'unreachable' | 'being_deleted' }>;
}

/**
 * A Spoolman spool whose own size differs from its filament's. Spoolman
 * stamps a spool's size when it is created; the old BamDude form wrote a
 * changed label weight to the filament instead.
 */
export interface SpoolmanSizeMismatch {
  id: number;
  /** The spool as the inventory list maps it — what the naming template reads. */
  spool: {
    id?: number;
    brand?: string | null;
    material?: string | null;
    subtype?: string | null;
    color_name?: string | null;
    color_name_is_synthesized?: boolean;
    slicer_filament_name?: string | null;
    note?: string | null;
    rgba?: string | null;
  };
  /** Grams: the spool's own size, which every figure is now computed from. */
  initial_weight: number;
  /** Grams: its filament's size, which the old form showed and edited. */
  filament_weight: number;
  remaining_weight: number | null;
}

export interface SkippedSpool {
  location: string;
  code: 'no_tag' | 'auto_add_off';
  reason: string;
  filament_type: string | null;
  color: string | null;
}

export interface SpoolmanSyncResult {
  success: boolean;
  synced_count: number;
  skipped_count: number;
  skipped: SkippedSpool[];
  errors: string[];
}

export interface UnlinkedSpool {
  id: number;
  filament_name: string | null;
  filament_material: string | null;
  filament_vendor: string | null;
  filament_color_hex: string | null;
  remaining_weight: number | null;
  location: string | null;
}

export interface LinkedSpoolInfo {
  id: number;
  remaining_weight: number | null;
  filament_weight: number | null;
}

export interface LinkedSpoolsMap {
  linked: Record<string, LinkedSpoolInfo>; // tag (uppercase) -> spool info
}

export interface SpoolmanVendor {
  id: number;
  name: string;
}

export interface SpoolmanFilamentEntry {
  id: number;
  name: string;
  material: string | null;
  color_hex: string | null;
  color_name: string | null;
  weight: number | null;
  spool_weight: number | null;
  vendor: SpoolmanVendor | null;
}

export interface SpoolmanSlotAssignmentEnriched {
  printer_id: number;
  printer_name: string | null;
  ams_id: number;
  tray_id: number;
  spoolman_spool_id: number;
  ams_label: string | null;
}

export interface SpoolmanFilamentPatch {
  name?: string | null;
  spool_weight?: number | null;
  keep_existing_spools?: boolean;
}

export interface SpoolmanBulkCreateResult {
  created: InventorySpool[];
  failed: number;
  failed_count: number;
  requested_count: number;
  first_error?: string;
}

// Inventory types
export interface InventorySpool {
  id: number;
  material: string;
  subtype: string | null;
  color_name: string | null;
  /** True iff color_name was synthesised from subtype (no real value stored
   *  in spool.extra.bambu_color_name or filament.color_name). Surfaced so
   *  the edit form leaves the input blank instead of round-tripping the
   *  synth value back as if it were a real edit. Upstream Bambuddy #1319/
   *  #1357. Optional for back-compat with older Spoolman-mode responses. */
  color_name_is_synthesized?: boolean;
  rgba: string | null;
  brand: string | null;
  label_weight: number;
  core_weight: number;
  /** Spoolman mode: false when the spool carries an empty weight of its own,
   *  true when ``core_weight`` is its filament's, its vendor's or the 250 g
   *  fallback. Absent in built-in mode. */
  core_weight_is_inherited?: boolean;
  core_weight_catalog_id: number | null;
  weight_used: number;
  /** Baseline anchor for the resettable "Total Consumed" display. The
   *  Inventory page renders consumed as `max(0, weight_used - baseline)`;
   *  the per-spool / bulk "Reset usage to 0" action stamps
   *  `baseline = weight_used` so the counter zeroes without touching
   *  remaining (which keeps using `label_weight - weight_used`).
   *  Optional for back-compat with pre-m075 / pre-#1390 servers. */
  weight_used_baseline?: number;
  /** The weight was entered by hand: no AMS weight sync writes it until the
   *  operator unlocks it (prints still charge it). Built-in inventory only. */
  weight_locked?: boolean;
  slicer_filament: string | null;
  slicer_filament_name: string | null;
  /** Spoolman only. The saved preset name before the catalog name fallback. */
  stored_slicer_filament_name?: string | null;
  // Family link (spec A §5.1): the catalog identity ("GFG99" / "P122e532").
  filament_family_id?: string | null;
  nozzle_temp_min: number | null;
  nozzle_temp_max: number | null;
  note: string | null;
  added_full: boolean | null;
  last_used: string | null;
  // Last drying: stamped when an AMS drying cycle that held the spool ran at
  // least half its length, or set by hand. Temperature and hours are null
  // when unknown (a date set by hand, a cycle BamDude did not start or watch).
  last_dried_at?: string | null;
  last_dried_temp?: number | null;
  last_dried_hours?: number | null;
  encode_time: string | null;
  tag_uid: string | null;
  tray_uuid: string | null;
  data_origin: string | null;
  tag_type: string | null;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  cost_per_kg: number | null;
  // Spoolman rows only, read-only: the per-kg rate a print off the spool is
  // charged — its own price, else its filament's. Never sent back by the form.
  effective_cost_per_kg?: number | null;
  purchase_date: string | null;
  // "1.75" | "2.85" — NOT NULL on the DB side (defaulted in m020), but
  // typed as string here to keep the dropdown binding straightforward.
  filament_diameter: string;
  // Position inside a purchase bundle / batch. Solo spools stay NULL;
  // the quick-add auto-increment fills 1..N server-side.
  lot: number | null;
  last_scale_weight: number | null;
  last_weighed_at: string | null;
  // B.1 — multi-colour gradient stops + visual effect overlay.
  extra_colors: string | null;
  effect_type: string | null;
  // B.8 — per-spool category + low-stock threshold override (%, 1..99).
  category: string | null;
  low_stock_threshold_pct: number | null;
  storage_location?: string | null;
  location_id?: number | null;
  purchase_location?: string | null;
  /** The operator's own article code for the filament. In Spoolman mode it is
   *  the filament's ``article_number`` and is edited in Spoolman. */
  material_number?: string | null;
  /** Nested K-profiles. `null` on paged list rows unless the request sent
   *  `include_k_profiles=true` (task 4) — "not requested", distinct from
   *  "requested, none" (`[]`). Legacy flat responses always carry the array. */
  k_profiles?: SpoolKProfile[] | null;
  /** Informational: present only on the spool returned by the Spoolman slot
   *  assign, and only when that assign REPLACED a different spool on the slot
   *  (spec 2026-09-13 §3.3). The dialog reports the replacement from its own
   *  display names, so nothing branches on this — it is for logs and scripts. */
  replaced_spoolman_spool_id?: number | null;
}

/** The Spoolman slot assign's answer: the spool, and whether the slot was
 *  configured. An offline printer's slot is configured once it is back
 *  (upstream #3771), as the built-in assign answers. */
export interface SpoolmanSlotAssignResult extends InventorySpool {
  configured?: boolean;
  pending_config?: boolean;
  printer_offline?: boolean;
}

// ── Server-driven spool list (task 4, 2026-08-29 server-driven-lists) ────────
// Params for the paged GET /inventory/spools surface (tasks 1-3). Consumed
// by paged inventory and bounded local pickers; legacy flat getSpools remains
// available for scripts and callers that intentionally need the whole list.
export interface SpoolListParams {
  /** ⚠️ ALWAYS send this from tab-scoped UI: the paged branch ignores the
   *  legacy `include_archived` entirely, and omitting `archived` means "both
   *  tabs at once" — a view the old client never had (T1 review finding 6). */
  archived?: 'active' | 'archived';
  usage?: 'used' | 'new' | 'lowstock';
  material?: string;
  brand?: string;
  /** Raw color_name values. Colour-name resolution stays client-side (the
   *  colour catalog lives in ColorCatalogProvider): the page groups the
   *  facets' raw (color_name, rgba) pairs by resolved name and sends the
   *  chosen group's raw lists back — see the facets endpoint (task 2). */
  colors?: string[];
  /** Raw rgba values, matched only where color_name IS NULL. */
  color_rgbas?: string[];
  /** Exact category, or '__none__' for uncategorised. */
  category?: string;
  /** Exact material number, or '__none__' for spools without one. */
  material_number?: string;
  catalog_id?: number;
  /** Location id digits, or '__none__' for no location. */
  location_id?: string;
  stock?: 'stock' | 'configured';
  assigned?: 'assigned' | 'unassigned';
  q?: string;
  /** `<column>_asc|_desc` over the server sort map (task 1). Grouped mode
   *  accepts only display_name/material/brand/color_name — the page
   *  sanitizes before sending (a 400 must be unreachable from the UI). */
  sort_by?: string;
  page?: number;
  per_page?: number;
  all?: boolean;
  /** Cards-view opt-in: serialize each row's full k_profiles array (JSON
   *  null otherwise). Serialization-only on the server — rows are
   *  eager-loaded either way. */
  include_k_profiles?: boolean;
}

/** Slim paged list row — an InventorySpool whose `k_profiles` is null unless
 *  `include_k_profiles` asked for it, plus the scalar count. */
export type SpoolListItem = InventorySpool & { k_profile_count: number };

export interface SpoolListPage {
  items: SpoolListItem[];
  meta: PaginationMeta;
}

/** Why ``#<id>`` found nothing in the slot-assignment picker. */
export interface SpoolPickerMiss {
  reason: 'not_found' | 'archived' | 'other_slot' | 'this_slot';
  spool_id: number;
  printer_id?: number | null;
  printer_name?: string | null;
  ams_id?: number | null;
  tray_id?: number | null;
}

export interface SpoolPickerPage extends SpoolListPage {
  miss?: SpoolPickerMiss | null;
}

/** One grouped-mode row (`group_similar=true`, task 3). Text key fields come
 *  back COALESCED (`''` where the column is NULL — that IS the key); compare
 *  null-vs-empty against `representative`'s raw fields, never these. */
export interface SpoolGroupItem {
  material: string;
  subtype: string;
  brand: string;
  color_name: string;
  rgba: string;
  label_weight: number;
  group_count: number;
  /** Complete member ids, ascending — group expansion + selection feed. */
  ids: number[];
  /**
   * Real sums over the members. Members may be started (only a spool loaded
   * in a printer stays out of a group), so the header must read these rather
   * than multiply the representative's figures by `group_count`.
   */
  remaining_total: number;
  weight_used_total: number;
  core_weight_total?: number;
  /** The sum of scale readings when every member was weighed. */
  scale_weight_total?: number | null;
  /** The min(id) member, in the slim list projection. */
  representative: SpoolListItem;
}

export interface SpoolGroupPage {
  items: SpoolGroupItem[];
  meta: PaginationMeta;
}

export interface SpoolFacetColor {
  color_name: string | null;
  rgba: string | null;
}

/** Distinct dropdown values under one archived tab (task 2). Locations are
 *  deliberately absent — the dropdown already reads GET /inventory/locations.
 *  ⚠️ Exactly these five keys: `hasUncategorized`/`hasUnsetStorageLocation`
 *  are NOT in the contract — the page offers the "None" buckets
 *  unconditionally instead (a zero-row filter is harmless). */
export interface SpoolFacets {
  materials: string[];
  brands: string[];
  categories: string[];
  material_numbers?: string[];
  catalog_ids: number[];
  colors: SpoolFacetColor[];
}

/** One chip of the stats bar's "By material" card. Served heaviest-first. */
export interface InventoryMaterialStat {
  material: string;
  count: number;
  remaining_g: number;
}

/** What is left of one material, subtype, stored color and brand: `GET /inventory/stats/by-color`, live spools only. */
export interface InventoryColorStat {
  material: string;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  rgba: string | null;
  extra_colors: string | null;
  effect_type: string | null;
  count: number;
  remaining_g: number;
}

/** GET /inventory/stats (task 5) — the stats bar, aggregated server-side.
 *  Scopes differ per field, exactly as the client memo it replaced had them:
 *  `total_spools` counts every row (archived included — it is the "Reset all
 *  usage" target count, not a card); `total_consumed_g` also spans archived
 *  rows (past consumption is history); everything else is live spools only. */
export interface InventoryStats {
  total_spools: number;
  active_spools: number;
  total_weight_g: number;
  total_consumed_g: number;
  by_material: InventoryMaterialStat[];
  low_stock_count: number;
}

/** Shared query-string builder for the paged spool surface. `page` is ALWAYS
 *  sent — it is the compat switch that flips GET /inventory/spools from the
 *  legacy flat array to the `{items, meta}` envelope (same convention as
 *  getLibraryFilesPaged). */
function spoolListSearchParams(params: SpoolListParams): URLSearchParams {
  const qs = new URLSearchParams();
  if (params.archived) qs.set('archived', params.archived);
  if (params.usage) qs.set('usage', params.usage);
  if (params.material) qs.set('material', params.material);
  if (params.brand) qs.set('brand', params.brand);
  for (const c of params.colors ?? []) qs.append('colors', c);
  for (const r of params.color_rgbas ?? []) qs.append('color_rgbas', r);
  if (params.category) qs.set('category', params.category);
  if (params.material_number) qs.set('material_number', params.material_number);
  if (params.catalog_id !== undefined) qs.set('catalog_id', String(params.catalog_id));
  if (params.location_id) qs.set('location_id', params.location_id);
  if (params.stock) qs.set('stock', params.stock);
  if (params.assigned) qs.set('assigned', params.assigned);
  if (params.q) qs.set('q', params.q);
  if (params.sort_by) qs.set('sort_by', params.sort_by);
  if (params.include_k_profiles) qs.set('include_k_profiles', 'true');
  qs.set('page', String(params.page ?? 1));
  if (params.all) {
    qs.set('all', 'true');
  } else if (params.per_page) {
    qs.set('per_page', String(params.per_page));
  }
  return qs;
}

/**
 * The archive list's filters and sort as query parameters — what the list shows,
 * without its paging. The export asks for exactly these, so the file holds
 * what the list holds.
 */
export function archiveFilterSearchParams(params: ArchiveListParams): URLSearchParams {
  const qs = new URLSearchParams();
  if (params.printer_id) qs.set('printer_id', String(params.printer_id));
  if (params.project_id) qs.set('project_id', String(params.project_id));
  if (params.library_file_id) qs.set('library_file_id', String(params.library_file_id));
  if (params.date_from) qs.set('date_from', params.date_from);
  if (params.date_to) qs.set('date_to', params.date_to);
  if (params.search) qs.set('search', params.search);
  if (params.collection) qs.set('collection', params.collection);
  if (params.material) qs.set('material', params.material);
  if (params.colors) qs.set('colors', params.colors);
  if (params.color_mode && params.color_mode !== 'or') qs.set('color_mode', params.color_mode);
  if (params.favorites_only) qs.set('favorites_only', 'true');
  if (params.hide_failed) qs.set('hide_failed', 'true');
  if (params.hide_duplicates) qs.set('hide_duplicates', 'true');
  if (params.tag) qs.set('tag', params.tag);
  if (params.outcome) qs.set('outcome', params.outcome);
  if (params.sort_by) qs.set('sort_by', params.sort_by);
  return qs;
}

/** The filter-only subset for GET /inventory/spools/ids — same predicates as
 *  the paged list, no paging/sort (the endpoint takes none). */
function spoolFilterSearchParams(params: SpoolListParams): URLSearchParams {
  const qs = spoolListSearchParams(params);
  qs.delete('page');
  qs.delete('per_page');
  qs.delete('all');
  qs.delete('sort_by');
  qs.delete('include_k_profiles');
  return qs;
}

/** Query parameters as a JSON body: a key named in `lists` keeps every value. */
function searchParamsBody(qs: URLSearchParams, lists: string[] = []): Record<string, string | string[]> {
  const body: Record<string, string | string[]> = {};
  for (const key of new Set(qs.keys())) {
    body[key] = lists.includes(key) ? qs.getAll(key) : (qs.get(key) ?? '');
  }
  return body;
}

// Spool label printing (B.1).
export type SpoolLabelTemplate =
  | 'ams_holder_74x33'
  | 'ams_holder_75x55'
  | 'box_40x30'
  | 'box_62x29'
  | 'dymo_11352'
  | 'dymo_99012'
  | 'avery_5160'
  | 'avery_l7160';

export interface SpoolLabelEntry {
  id: number;
  /** Optional override for the label's bold central line. The frontend forwards
   *  the value composed by ``formatSpoolDisplayName`` against the user's
   *  ``settings.spool_display_template`` so the printed label matches the
   *  Inventory page. When omitted the backend interpolates that same setting
   *  itself — a label printed by an API key must read like one printed here. */
  display_name?: string | null;
}

/** Where an element sits, in millimetres from the top-left of the label. */
export interface LabelElementBox {
  x_mm: number;
  y_mm: number;
  w_mm: number;
  h_mm: number;
}

export interface LabelTextElement extends LabelElementBox {
  type: 'text';
  /** Placeholders in `{brand}` form, resolved server-side. ⚠️ An unknown one
   *  survives verbatim so a typo shows in the preview rather than as a gap. */
  content: string;
  size_mm: number;
  bold: boolean;
  italic: boolean;
  align: 'left' | 'center' | 'right';
  valign: 'top' | 'middle' | 'bottom';
  /** Text fitting inside the element's box. */
  fit: 'shrink' | 'clip' | 'wrap';
}

export interface LabelQrElement extends LabelElementBox {
  type: 'qr';
  content: string;
}

export interface LabelBarcodeElement extends LabelElementBox {
  type: 'barcode';
  content: string;
  symbology: 'code128' | 'code39' | 'ean13' | 'ean8' | 'upca' | 'itf';
}

export interface LabelSwatchElement extends LabelElementBox {
  type: 'swatch';
  content: string;
  /** The outline the colour is poured into. ⚠️ Multi-colour banding survives
   *  every shape — a two-colour spool is two colours whatever the outline. */
  shape: LabelSwatchShape;
}

export type LabelSwatchShape = 'rect' | 'circle' | 'rounded';

export type LabelTemplateElement =
  | LabelTextElement
  | LabelQrElement
  | LabelBarcodeElement
  | LabelSwatchElement;

export interface LabelTemplate {
  id: number;
  name: string;
  /** One line saying what the label is for, shown beside the name wherever a
   *  design is offered. The print dialog used to hard-code six of these as
   *  translation keys; making it editable is what stopped that. */
  description: string;
  width_mm: number;
  height_mm: number;
  shape: 'rect' | 'round';
  /** Which printer this design is drawn for. `driver` goes out as PDF and may
   *  use colour — it could be landing on an inkjet or a laser; `thermal` goes
   *  to a one-bit head, where a colour element is refused rather than dropped. */
  target: LabelTarget;
  /** What the label is about – its text resolves in that subject's vocabulary,
   *  and only that subject's print dialog offers it. */
  subject: LabelSubject;
  elements: LabelTemplateElement[];
  /** Set on the designs that shipped with BamDude. It resolves the names the
   *  print API accepts and records where the row came from.
   *
   *  ⚠️ It does NOT freeze the row — a seeded design is a starting point a
   *  person may redraw, and the edit reaches those automations too. Deleting
   *  one falls back to the shipped definition, so it reads as a reset. */
  builtin_key: string | null;
  is_builtin: boolean;
  created_at?: string | null;
  updated_at?: string | null;
}

/** What a template looks like before it has an id. */
export interface LabelTemplateInput {
  name: string;
  description: string;
  width_mm: number;
  height_mm: number;
  shape: 'rect' | 'round';
  target: LabelTarget;
  /** Omitted on a save, a design keeps its own; a new one is a spool's. */
  subject?: LabelSubject;
  elements: LabelTemplateElement[];
}

export type LabelTarget = 'driver' | 'thermal';

/** What a label is about: a spool on the shelf, or an order's bag of parts. */
export type LabelSubject = 'spool' | 'order';

export interface LabelPlaceholder {
  key: string;
  label: string;
  description: string;
  example: string;
}

export type LabelPageSize = 'A4' | 'A5' | 'letter' | '4x6';

/** A page geometry before it has an id. */
export interface LabelSheetInput {
  name: string;
  page_size: LabelPageSize;
  cell_width_mm: number;
  cell_height_mm: number;
  cols: number;
  rows: number;
  margin_top_mm: number;
  margin_left_mm: number;
  gap_x_mm: number;
  gap_y_mm: number;
}

export interface LabelSheet {
  id: number;
  name: string;
  builtin_key: string | null;
  page_size: LabelPageSize;
  cell_width_mm: number;
  cell_height_mm: number;
  cols: number;
  rows: number;
  margin_top_mm: number;
  margin_left_mm: number;
  gap_x_mm: number;
  gap_y_mm: number;
  /** Seeded, and read-only for the same reason a built-in design is. */
  is_builtin: boolean;
  /** What about this grid does not fit its paper, in words. Recomputed on every
   *  read — a geometry can stop fitting without anyone editing it, by changing
   *  the paper under it. */
  overflow: string[];
  /** The designs that fit one cell of this sheet, as the server judges it.
   *  ⚠️ Read this; never compare sizes here. The rule and its slack live in one
   *  backend function, which is also what a print is refused by. */
  fitting_design_ids: number[];
}

/** A rendered preview plus whatever went wrong drawing it. */
export interface LabelPreview {
  blob: Blob;
  warnings: string[];
}

/** The resolutions a label is saved as a picture at. */
export type LabelPictureDpi = 203 | 300 | 600;

/** Labels as pictures: one PNG for one label, a ZIP of them for several. */
export interface LabelPictures extends LabelPreview {
  /** What the server calls the file — the spool for one label, the batch for a ZIP. */
  filename: string | null;
}

/** A label printer attached to somebody's desktop, reached through a bridge. */
export interface LabelDevice {
  id: number;
  installation_id: string;
  driver: string;
  model: string | null;
  protocol_version: number | null;
  transport: string | null;
  address: string | null;
  name: string | null;
  /** ⚠️ False until a person adopts it. The bridge authenticating proves it is
   *  ours, not that this printer should be given our labels. */
  enabled: boolean;
  density: number;
  app_version: string | null;
  last_seen_at: string | null;
  cassette_barcode: string | null;
  /** Null when nobody has taught this barcode a size yet. */
  cassette_width_mm: number | null;
  cassette_height_mm: number | null;
  /** The designs that fit the loaded stock, as the server judges it. Null when
   *  the printer has not said what is loaded — it is then not judged at all. */
  fitting_design_ids: number[] | null;
  /** 0 = the printer says it has none; null = it did not say. */
  paper_state: number | null;
  power_level: number | null;
  /** The bridge answered but the printer behind it did not. For a network
   *  printer: whether it answered the last label sent to it. */
  printer_reachable: boolean;
  queued: number;
  /** The resolution it prints at. */
  dots_per_mm: number;
  /** A network printer's tape (a code of the media catalogue); null for a bridge. */
  media: string | null;
  /** Reached by the server over the network, not through a bridge (upstream #3612).
   *  Its ``address`` is null for whoever may not manage devices. */
  network: boolean;
}

export interface LabelDeviceUpdate {
  name?: string | null;
  enabled?: boolean;
  density?: number;
  /** A network printer only: ``host`` or ``host:port``. */
  address?: string;
  model?: string;
  media?: string;
}

export interface LabelNetworkDeviceCreate {
  name?: string | null;
  address: string;
  model: string;
  media: string;
}

export interface LabelNetworkMedia {
  id: string;
  die_cut: boolean;
  tape_mm: number;
  length_mm: number | null;
  printable_width_mm: number;
  printable_length_mm: number | null;
}

export interface LabelNetworkOptions {
  models: string[];
  media: LabelNetworkMedia[];
  default_port: number;
}

export interface LabelJob {
  id: number;
  device_id: number;
  spool_id: number | null;
  /** The order an order label was drawn for (G04 · N30); kept after the order is gone. */
  project_id: number | null;
  template_id: number | null;
  width_mm: number;
  height_mm: number;
  copies: number;
  status: string;
  attempts: number;
  error: string | null;
  claimed_at: string | null;
  created_at: string | null;
}

export interface LabelJobCreate {
  device_id: number;
  spools: SpoolLabelEntry[];
  /** Omitted, the server picks the design matching the loaded cassette — and
   *  refuses if nothing does, rather than guessing a size. */
  template_id?: number;
  copies?: number;
}

export interface LabelCassette {
  id: number;
  barcode: string;
  width_mm: number;
  height_mm: number;
  name: string | null;
}

/** One order to label, and what this bag holds – typed when printing, never stored. */
export interface OrderLabelEntry {
  project_id: number;
  quantity?: number | null;
  note?: string | null;
}

/** Order labels as a PDF: one label a page, or laid onto a sheet. */
export interface OrderLabelRequest {
  orders: OrderLabelEntry[];
  /** An order design; omitted, the one BamDude seeds. */
  template_id?: number;
  sheet_id?: number;
  starting_position?: number;
  /** The same label again for each order, side by side. */
  copies?: number;
}

export interface SpoolLabelRequest {
  spools: SpoolLabelEntry[];
  /** One of the six names this endpoint has always taken. Exclusive with
   *  ``template_id`` — naming both is refused rather than guessed at. */
  template?: SpoolLabelTemplate;
  /** A design from the label-template catalogue, by id. */
  template_id?: number;
  /** Paper to lay that design out on. Only meaningful beside ``template_id``. */
  sheet_id?: number;
  /** Black-and-white thermal printers: drop the colour swatch, which prints as
   *  a muddy grey block (#1870). The hex line still carries the colour.
   *  ⚠️ The text no longer widens into the freed space: the boxes are a design
   *  somebody placed, and rearranging them behind their back would be worse
   *  than the gap. */
  monochrome?: boolean;
  /** First free cell of a half-used sheet, 1-based, row by row (upstream #2879).
   *  Only with a sheet; the server refuses it past the sheet's last cell. */
  starting_position?: number;
}

export interface SpoolUsageRecord {
  id: number;
  spool_id: number;
  printer_id: number | null;
  print_name: string | null;
  weight_used: number;
  percent_used: number;
  status: string;
  cost: number | null;
  created_at: string;
  archive_id?: number | null;
  /** A calibration print's charge: shown as «Calibration», never linked to an archive. */
  is_calibration?: boolean;
}

// ── Farm-wide usage history — the Inventory page's History view (2026-09-01) ─
// The paged shape of GET /inventory/usage. Each row arrives with the spool's
// identity and the printer's NAME already on it: this list shows rows for
// spools the inventory list is not showing (archived, filtered out, deleted),
// so a client-side lookup against the spool list would render rows with no
// identity at all.

/** The spool a usage row charged, as it is NOW. Carries every field a display
 *  -name template can read (`SpoolNameFields`), because the name is composed in
 *  the browser and a row must read exactly like the same spool does in the
 *  table and on the cards. */
export interface SpoolUsageSpoolRef {
  id: number;
  material: string | null;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  rgba: string | null;
  slicer_filament_name: string | null;
  note: string | null;
  label_weight: number | null;
  weight_used: number | null;
  cost_per_kg: number | null;
  purchase_date: string | null;
  filament_diameter: string | null;
  lot: number | null;
  /** The spool has since been retired. The row stays — a history is never
   *  filtered by that — and the view marks it so nobody hunts a shelf. */
  archived: boolean;
}

export interface SpoolUsageListItem {
  id: number;
  spool_id: number;
  created_at: string;
  weight_used: number;
  percent_used: number;
  status: string;
  cost: number | null;
  print_name: string | null;
  archive_id: number | null;
  /** A calibration print's charge: shown as «Calibration», never linked to an archive. */
  is_calibration?: boolean;
  printer_id: number | null;
  printer_name: string | null;
  /** A retired printer is labelled generically, never by a name that may have
   *  been reused since — `printerLabel()` is the one place that decides. */
  printer_archived: boolean;
  /** Null only when the row outlived its spool — `spool_id` still names it. */
  spool: SpoolUsageSpoolRef | null;
}

export interface SpoolUsagePage {
  items: SpoolUsageListItem[];
  meta: PaginationMeta;
  /** Across the whole filter, not the page on screen. `cost` is null when no
   *  matching row carries one — 0.00 would read as "free", not "unpriced". */
  totals: { weight_used: number; cost: number | null };
}

export interface SpoolUsageFacets {
  statuses: string[];
  printers: { id: number; name: string | null; archived: boolean }[];
  materials: string[];
  brands: string[];
}

export interface UsageHistoryParams {
  q?: string;
  /** Repeatable — any of them matches. */
  status?: string[];
  /** Printer id as digits, or '__none__' for rows charged to no printer. */
  printer_id?: string;
  spool_id?: number;
  material?: string;
  brand?: string;
  /** The SPOOL's state. ⚠️ Omitted means BOTH, and that is this view's default —
   *  unlike the spool list, where a tab is always one or the other. */
  archived?: 'active' | 'archived';
  /** Whether the SPOOL sits in a printer. Omitted means both. */
  assigned?: 'assigned' | 'unassigned';
  /** Absolute instants, NOT calendar days: the picker's local days are turned
   *  into UTC boundaries here, because only the client knows the timezone.
   *  `date_to` is EXCLUSIVE — send the start of the day after. */
  date_from?: string;
  date_to?: string;
  sort_by?: string;
  page?: number;
  per_page?: number;
  all?: boolean;
}

/** The History view's query string — one builder for both inventories' feeds.
 *  `page` is always set: neither feed is ever fetched unpaged from the browser. */
function usageHistoryQuery(params: UsageHistoryParams): string {
  const qs = new URLSearchParams();
  if (params.q) qs.set('q', params.q);
  for (const status of params.status ?? []) qs.append('status', status);
  if (params.printer_id) qs.set('printer_id', params.printer_id);
  if (params.spool_id !== undefined) qs.set('spool_id', String(params.spool_id));
  if (params.material) qs.set('material', params.material);
  if (params.brand) qs.set('brand', params.brand);
  if (params.archived) qs.set('archived', params.archived);
  if (params.assigned) qs.set('assigned', params.assigned);
  if (params.date_from) qs.set('date_from', params.date_from);
  if (params.date_to) qs.set('date_to', params.date_to);
  if (params.sort_by) qs.set('sort_by', params.sort_by);
  qs.set('page', String(params.page ?? 1));
  if (params.all) {
    qs.set('all', 'true');
  } else if (params.per_page) {
    qs.set('per_page', String(params.per_page));
  }
  return qs.toString();
}

/** Which Spoolman the usage history on screen belongs to. `previous_rows` > 0:
 *  the Spoolman address changed and that many rows recorded against the
 *  previous address are kept apart until the operator says it is the same
 *  database. */
export interface SpoolmanUsageSourceState {
  has_source: boolean;
  rows: number;
  previous_url: string | null;
  previous_rows: number;
}

export interface SpoolKProfile {
  id: number;
  spool_id: number;
  printer_id: number;
  extruder: number;
  nozzle_diameter: string;
  nozzle_type: string | null;
  k_value: number;
  name: string | null;
  cali_idx: number | null;
  setting_id: string | null;
  auto_linked: boolean;
  created_at: string;
}

export interface SpoolKProfileInput {
  printer_id: number;
  extruder?: number;
  nozzle_diameter?: string;
  nozzle_type?: string | null;
  k_value: number;
  name?: string | null;
  cali_idx?: number | null;
  setting_id?: string | null;
}

export interface SpoolAssignment {
  id: number;
  spool_id: number;
  printer_id: number;
  printer_name: string | null;
  ams_id: number;
  tray_id: number;
  fingerprint_color: string | null;
  fingerprint_type: string | null;
  spool?: InventorySpool | null;
  configured: boolean;
  pending_config?: boolean;  // Slot was empty at assign time; will configure on insert
  // The printer was not connected: nothing was sent, the slot is configured
  // once it is back (upstream #3771). pending_config is true with it.
  printer_offline?: boolean;
  // A code when the slot was told a generic profile instead of the spool's own
  // filament ('family_unresolved' | 'user_preset_unsupported'); worded by the UI.
  slot_degraded?: string | null;
  created_at: string;
  ams_label?: string | null;  // User-defined friendly name for the AMS unit
  /** Informational: the spool this assign replaced on the slot, `null` for a
   *  first assignment and for the idempotent re-assign of the same spool
   *  (spec 2026-09-13 §3.3). Nothing in the UI branches on it — the replace
   *  toast is composed from the dialog's own display names. */
  replaced_spool_id?: number | null;
}

// Stock forecasting (upstream #1184) — per-SKU reorder configuration +
// shopping list. The forecast math itself is server-side since the
// 2026-08-29 forecast-server-side cycle (backend forecast_engine is the one
// math owner); these types describe the persistence layer.
export interface FilamentSkuSettings {
  id: number;
  material: string;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  lead_time_days: number;
  safety_margin_value: number;
  safety_margin_unit: 'days' | 'g' | 'kg';
  alerts_snoozed: boolean;
}

export interface ShoppingListItem {
  id: number;
  material: string;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  quantity_spools: number;
  note: string | null;
  status: 'pending' | 'purchased' | 'received';
  purchased_at: string | null;
  added_at: string;
}

export interface ShoppingListItemCreate {
  material: string;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  quantity_spools: number;
  note?: string | null;
}

// ── Server-computed forecast (task 4, 2026-08-29 forecast-server-side) ──────
// Wire mirror of backend/app/schemas/forecast.py — every Optional stays
// nullable, dates are "YYYY-MM-DD" UTC calendar days rendered as-is (spec
// §2.1 deviation). The panel is a renderer: nothing here is recomputed.

/** One finished SKU row — `forecast_engine.SkuForecastRow`, serialized. */
export interface SkuForecastRow {
  material: string | null;
  subtype: string | null;
  brand: string | null;
  color_name: string | null;
  /** The group's swatch — first non-null rgba, live spools preferred. */
  rgba: string | null;
  total_spools: number;
  total_remaining_g: number;
  total_label_g: number;
  /** Mean label_weight over EVERY spool of the SKU, archived included — the
   *  one archived-inclusive weight on this row (every total above describes
   *  live STOCK). null, never 0, when no spool of the SKU carries a label
   *  weight, so a consumer's own fallback beats a fabricated size. */
  avg_spool_label_g: number | null;
  total_used_g: number;
  rate_g_day: number | null;
  rate_tier: 'history' | 'delta' | 'none';
  std_dev: number | null;
  eff_lead_time_days: number;
  /** Always a real number in practice (placeholder margin at rate null). */
  safety_stock_g: number | null;
  /** 0.0 at rate null — never null in practice; schema mirror keeps the |null. */
  reorder_point_g: number | null;
  days_remaining: number | null;
  projected_empty_date: string | null;
  days_until_rop: number | null;
  /** Clamped at today server-side while days_until_rop keeps its raw negative. */
  reorder_trigger_date: string | null;
  stock_break_alert: boolean;
  reorder_alert: boolean;
  alerts_snoozed: boolean;
  /** LIVE spools of the group, ascending id — the lazy expanded row's exact
   *  membership (the spool list cannot filter on subtype or NULL fields). */
  spool_ids: number[];
  /** Promised to active orders - plan not yet printed plus what waits in the
   *  queues - projected onto this SKU by the server. 0 with no orders. */
  reserved_g: number;
  /** max(0, total_remaining_g - reserved_g). Drives Reorder By and the reorder alert. */
  free_g: number;
  /** reserved_g > total_remaining_g - orders need more than the shelf holds. */
  over_committed: boolean;
}

/** Need in a material+colour no live SKU carries - listed under the table, never a row. */
export interface UnmatchedReserved {
  material: string;
  colour: string | null;
  grams: number;
}

export interface ForecastListPage {
  items: SkuForecastRow[];
  meta: PaginationMeta;
  /** Un-snoozed alert rows across the WHOLE farm — filters never move it. */
  alert_count: number;
  global_lead_time_days: number;
  unmatched_reserved: UnmatchedReserved[];
  /** One or more active order prints has no per-filament slicer weight. */
  reserved_incomplete: boolean;
}

/** What the defects sent with a plate's answer leave to be corrected on a shelf by hand – they were saved either
 *  way. 0 when no defects travelled with the answer. */
export interface ShelfByHand {
  /** The product parts whose free-stock correction the ledger refused: already spent. */
  ledger_refused_parts?: number;
  /** Of the pieces just called defective, those the print's order had received or given to free stock. */
  defects_already_used?: number;
}

export interface PlateAnswerBody {
  /** The run shown beside the controls; server refuses if another run now waits. */
  expected_archive_id?: number;
  expected_gate_token?: string;
  defects?: DefectsWriteBody;
  /** «Repeat without order»: the explicit choice, made before sending (WS-13 E13 R11). */
  without_order?: boolean;
}

export interface ForecastListParams {
  page?: number;
  per_page?: number;
  all?: boolean;
  /** `<key>_asc|_desc` over material|spools|used|days_left|stock|empty_by|
   *  reorder_by. ⚠️ An unknown key is a REAL 400 — persisted values must be
   *  sanitized BEFORE they reach a request (ForecastPanel.sanitizeSort). */
  sort_by?: string;
  material?: string;
  brand?: string;
  alerts_only?: boolean;
}

export interface ForecastChartSeriesEntry {
  sku: {
    material: string | null;
    subtype: string | null;
    brand: string | null;
    color_name: string | null;
  };
  rgba: string | null;
  /** The dashed per-series reference line. */
  rop_g: number;
  /** Day-bucketed burn, sparse (only days with usage), ascending dates. */
  usage: [string, number][];
  /** Depletion from today at the row's rate; clamps at 0 and stops there. */
  projection: [string, number][];
}

export interface ForecastChartResponse {
  series: ForecastChartSeriesEntry[];
}

export interface ForecastLogisticsRow {
  /** Join key to the shopping-list rows the panel already holds. */
  item_id: number;
  /** Null = the "no usage data" case (no forecast row, or no positive rate).
   *  When present the arrival date appears TWICE (pre/post bump) so a
   *  type="linear" area renders the vertical step. */
  series: [string, number][] | null;
  arrival_day: number | null;
  rop_g: number | null;
  safety_stock_g: number | null;
  /** The break banner's headline number — the client's stockBreaksAt memo
   *  verbatim, served. NOT derivable from the series (rounding zeroes a day
   *  later in general) — always render from this field. */
  stock_break_day: number | null;
  /** Guaranteed === (stock_break_day !== null). */
  stock_break_before_arrival: boolean;
}

// Update types
export interface VersionInfo {
  version: string;
  repo: string;
}

export interface UpdateCheckResult {
  update_available: boolean;
  current_version: string;
  latest_version: string | null;
  is_prerelease?: boolean;
  release_name?: string;
  release_notes?: string;
  release_url?: string;
  published_at?: string;
  error?: string;
  message?: string;
  is_docker?: boolean;
  is_ha_addon?: boolean;
  is_windows_installer?: boolean;
  update_method?: 'docker' | 'git' | 'ha_addon' | 'windows_installer';
  installer_download_url?: string | null;
  /** ⚠️ A GUESS, and a prefill only — never the saved setting. Read the saved
   *  `docker_compose_dir` from settings; fall back to this when it is empty. */
  compose_dir_detected?: string | null;
}

export interface UpdateStatus {
  status: 'idle' | 'checking' | 'downloading' | 'installing' | 'complete' | 'error';
  progress: number;
  message: string;
  error: string | null;
  /** The STEP component's own result of a completed update: `ok`, `skipped` (not enabled) or a closed reason. */
  step_preview?: string;
}

// Maintenance types
// "hours" = print hours, "days" = calendar days, "prints" = successful prints,
// "grams" = grams of filament printed (N47, upstream #3086).
export type MaintenanceIntervalType = 'hours' | 'days' | 'prints' | 'grams';

export interface MaintenanceType {
  id: number;
  name: string;
  type_code: string | null;
  description: string | null;
  default_interval_hours: number;
  interval_type: MaintenanceIntervalType;
  icon: string | null;
  wiki_url: string | null;  // Documentation link
  printer_models: string[];  // ["*"] = all models, or specific model codes
  is_system: boolean;
  created_at: string;
}

export interface MaintenanceTypeCreate {
  name: string;
  description?: string | null;
  default_interval_hours?: number;
  interval_type?: MaintenanceIntervalType;
  icon?: string | null;
  wiki_url?: string | null;
  printer_models?: string[];
}

export interface MaintenanceStatus {
  id: number;
  printer_id: number;
  printer_name: string;
  printer_model: string | null;
  maintenance_type_id: number;
  maintenance_type_name: string;
  maintenance_type_code: string | null;
  maintenance_type_icon: string | null;
  maintenance_type_wiki_url: string | null;  // Custom wiki URL from type
  enabled: boolean;
  interval_hours: number;  // In the interval type's unit: print hours, days, prints or grams
  interval_type: MaintenanceIntervalType;
  current_hours: number;
  hours_since_maintenance: number;
  hours_until_due: number;
  days_since_maintenance: number | null;  // For days type
  days_until_due: number | null;  // For days type
  // For the counted types (N47): prints, or grams of filament, since the task
  // was last done, and what is left of the interval.
  count_since_maintenance?: number | null;
  count_until_due?: number | null;
  is_due: boolean;
  is_warning: boolean;
  last_performed_at: string | null;
  /** The printer's own reminders that concern this task, if it is enabled (Extended maintenance). */
  printer_asks?: PrinterReminder[];
}

/** A maintenance reminder the printer reports now (its HMS code), and the enabled tasks it concerns. */
export interface PrinterReminder {
  code: string;
  /** The HMS catalogue's text, in the system language; null for an uncatalogued code. */
  text: string | null;
  task_ids: number[];
}

export interface PrinterMaintenanceOverview {
  printer_id: number;
  printer_name: string;
  printer_model: string | null;
  printer_location: PrinterLocation | null;
  total_print_hours: number;
  maintenance_items: MaintenanceStatus[];
  due_count: number;
  warning_count: number;
  /** Every reminder the printer reports now; empty while Extended maintenance is off. */
  printer_reminders?: PrinterReminder[];
}

export interface MaintenanceHistory {
  id: number;
  // NULL once the item, or its printer, is gone: the entry stays (N09).
  printer_maintenance_id: number | null;
  performed_at: string;
  hours_at_maintenance: number;
  notes: string | null;
}

// One History-tab entry, with the names as they were at the reset (N09): they outlive
// the printer, the task and the performer.
export interface MaintenanceHistoryEntry {
  id: number;
  printer_maintenance_id: number | null;
  printer_id: number | null;
  performed_at: string;
  hours_at_maintenance: number;
  notes: string | null;
  printer_name: string | null;
  maintenance_type_name: string | null;
  performed_by_user_id: number | null;
  performed_by_chat_id: number | null;
  // The user's name, else the Telegram chat's label; null when nobody is known.
  performed_by_name: string | null;
  // The «Extended maintenance» downtime record the reset was done in; null once it is deleted.
  downtime_record_id: number | null;
}

export interface MaintenanceHistoryPage {
  items: MaintenanceHistoryEntry[];
  total: number;
  page: number;
  per_page: number;
  last_page: number;
}

export interface MaintenanceSummary {
  total_due: number;
  total_warning: number;
  printers_with_issues: Array<{
    printer_id: number;
    printer_name: string;
    due_count: number;
    warning_count: number;
  }>;
}

// -- Extended maintenance: the downtime journal and the spare-parts catalog --
// Every route answers 404 `extended_maintenance_off` while the farm keeps no journal.

/** A cause's category (backend `schemas/downtime.CauseCategory`). */
export type DowntimeCauseCategory =
  | 'hotend' | 'extruder' | 'motion' | 'bed' | 'ams' | 'electrics' | 'firmware' | 'operator' | 'planned' | 'other';

/** What opened a record or joined it. */
export type DowntimeEventKind = 'hms' | 'print_failed' | 'ai_detection' | 'maintenance_mode' | 'offline' | 'printer_reminder';

export interface DowntimeCause {
  id: number;
  /** A seeded cause's stable code; null for the farm's own. */
  cause_code: string | null;
  /** In the system language: a seeded cause by its code while it keeps the seeded name. */
  name: string;
  category: DowntimeCauseCategory;
  planned: boolean;
  sort_order: number;
  is_archived: boolean;
  /** The printer models it is offered for (model names as the maintenance types' picker has them); `['*']` — every model. */
  printer_models: string[];
  /** Offered only for a printer with Swap Mode on. */
  swap_mode_only: boolean;
}

/** Which printer a cause list is for: a new record's printer, or the records it would be given to. */
export type DowntimeCauseScope = { printerId: number } | { recordIds: number[] };

/** A cause as the editor writes it. */
export interface DowntimeCauseWrite {
  name?: string;
  category?: DowntimeCauseCategory;
  planned?: boolean;
  sort_order?: number;
  is_archived?: boolean;
  printer_models?: string[];
  swap_mode_only?: boolean;
}

/** A row of the journal. Times are naive UTC, as the maintenance history. */
export interface DowntimeRecord {
  id: number;
  /** null once the printer is deleted; `printer_name` is the name it had. */
  printer_id: number | null;
  printer_name: string;
  state: 'open' | 'closed';
  started_at: string;
  ended_at: string | null;
  /** What the triggers saw, kept when a person corrects the times. */
  auto_started_at: string | null;
  auto_ended_at: string | null;
  duration_seconds: number | null;
  hours_at_start: number | null;
  hours_at_end: number | null;
  cause_id: number | null;
  cause_name: string | null;
  cause_category: DowntimeCauseCategory | null;
  description: string | null;
  not_downtime: boolean;
  /** 'system' (a trigger) or 'user'. */
  opened_by: string;
  opened_by_user_id: number | null;
  handled_by_user_id: number | null;
  handled_by_chat_id: number | null;
  handled_by_name: string | null;
  /** The kinds of its events, first seen first. */
  event_kinds: DowntimeEventKind[];
  created_at: string;
  updated_at: string;
}

export interface DowntimeEvent {
  id: number;
  kind: DowntimeEventKind;
  occurred_at: string;
  hms_code: string | null;
  hms_text: string | null;
  archive_id: number | null;
  print_name: string | null;
  detector: string | null;
  /** The frame the alert carried, as a photo of the record. */
  photo_id: number | null;
}

/** A maintenance task done from the record (its history entry). */
export interface DowntimeTask {
  id: number;
  printer_maintenance_id: number | null;
  maintenance_type_name: string | null;
  performed_at: string;
  hours_at_maintenance: number;
  performed_by_name: string | null;
  notes: string | null;
}

/** A spare part used in the repair (stage A: no stock moves, no money). */
export interface DowntimeUsedPart {
  id: number;
  item_id: number;
  item_name: string;
  unit: string;
  quantity: number;
  note: string | null;
  created_at: string;
}

export interface DowntimePhoto {
  id: number;
  record_id: number;
  original_name: string | null;
  caption: string | null;
  width: number;
  height: number;
  size_bytes: number;
  uploaded_by_user_id: number | null;
  created_at: string;
}

export interface DowntimeRecordDetail extends DowntimeRecord {
  printer_model: string | null;
  events: DowntimeEvent[];
  tasks: DowntimeTask[];
  /** Parts noted before the stock (stage A): read-only history, removable to correct it. */
  parts: DowntimeUsedPart[];
  /** The lines of the stock acts linked to the record. */
  acts: SparePartRecordLine[];
  /** What its installs and repairs took out of the stock — the server's sum, a reversed act counting nothing. */
  parts_cost: number;
  photos: DowntimePhoto[];
}

export interface DowntimeRecordPage {
  items: DowntimeRecord[];
  total: number;
}

/** The menu's badge: records open now, and closed ones still without a cause — in the caller's scope. */
export interface DowntimeSummary {
  open: number;
  without_cause: number;
}

export type DowntimeStatsGrouping = 'printer' | 'model' | 'cause';

/** One row of the downtime statistics, or the farm's total — the server's figures; `null` = unknown. */
export interface DowntimeStatsRow {
  /** The printer's or cause's id, the model's name; `null` for the total, a deleted printer, no cause. */
  key: number | string | null;
  label: string;
  failures: number;
  downtime_hours: number;
  planned_hours: number;
  /** MTTR: the mean of the closed failures. */
  mttr_hours: number | null;
  print_hours: number | null;
  /** MTBF: print hours per failure. */
  mtbf_hours: number | null;
  /** `null` on every row when the caller may not see the stock's money. */
  repair_cost: number | null;
}

export interface DowntimeStats {
  rows: DowntimeStatsRow[];
  total: DowntimeStatsRow;
}

export interface DowntimeStatsQuery {
  by: DowntimeStatsGrouping;
  /** Local dates, `YYYY-MM-DD`; absent = all time. */
  date_from?: string;
  date_to?: string;
}

/** Why a printer stood without an incident (spec downtime-waits); the frontend names each. */
export type DowntimeWaitReason =
  | 'filament_runout'
  | 'door_open'
  | 'slicer_pause'
  | 'person_pause'
  | 'plate_check'
  | 'printer_message'
  | 'unknown'
  | 'plate_not_cleared'
  | 'farm_startup_hold'
  | 'plate_changer_empty';

/** A pause that was no incident: the printer stood for a person. */
export interface DowntimeWait {
  id: number;
  /** null once the printer is deleted; `printer_name` is the name it had. */
  printer_id: number | null;
  printer_name: string;
  reason: DowntimeWaitReason;
  hms_code: string | null;
  hms_text: string | null;
  started_at: string;
  ended_at: string | null;
  /** Closed waits only. */
  duration_seconds: number | null;
  /** BamDude was not watching at that bound (a restart, a reconnect): the moment it saw it. */
  start_approximate: boolean;
  end_approximate: boolean;
  /** Kept in the list, counted nowhere. */
  not_counted: boolean;
  note: string | null;
  archive_id: number | null;
  print_name: string | null;
}

export interface DowntimeWaitPage {
  items: DowntimeWait[];
  total: number;
}

export interface DowntimeWaitQuery {
  printer_id?: number;
  reason?: DowntimeWaitReason;
  include_not_counted?: boolean;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

/** Only what is sent changes; a null or empty note clears it. */
export interface DowntimeWaitUpdate {
  not_counted?: boolean;
  note?: string | null;
}

export type DowntimeWaitStatsGrouping = 'printer' | 'model' | 'reason';

/** One row of the waits' figures, or the farm's total — the server's; `null` = unknown. */
export interface DowntimeWaitStatsRow {
  /** The printer's id, the model's name, the reason's code; `null` for the total and a deleted printer. */
  key: number | string | null;
  /** A reason row's label is its code. */
  label: string;
  waits: number;
  wait_hours: number;
  /** Incidents and waits together, an overlap once; `null` on a reason row. */
  stood_hours: number | null;
}

export interface DowntimeWaitStats {
  rows: DowntimeWaitStatsRow[];
  total: DowntimeWaitStatsRow;
}

export interface DowntimeWaitStatsQuery {
  by: DowntimeWaitStatsGrouping;
  /** Local dates, `YYYY-MM-DD`; absent = all time. */
  date_from?: string;
  date_to?: string;
}

export interface DowntimeRecordQuery {
  printer_id?: number;
  state?: 'open' | 'closed' | 'all';
  without_cause?: boolean;
  include_dismissed?: boolean;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface DowntimeRecordCreate {
  printer_id: number;
  started_at: string;
  ended_at?: string | null;
  cause_id?: number | null;
  description?: string | null;
  /** Opened from the printer's own reminder: its code, which becomes the first event (422 once the printer stops asking). */
  reminder_code?: string | null;
}

/** Only what is sent changes; an open record's end is set by closing it. */
export interface DowntimeRecordUpdate {
  started_at?: string;
  ended_at?: string;
  cause_id?: number | null;
  description?: string | null;
}

export interface DowntimeHmsExclusion {
  id: number;
  /** 8 or 16 hex digits; `?` stands for any digit. */
  pattern: string;
  note: string | null;
  /** The HMS catalogue's text of a code the pattern matches (a built-in row has no note). */
  description: string | null;
  seeded: boolean;
  created_at: string;
}

export interface SparePartCharacteristic {
  id: number;
  group_id: number;
  name: string;
  numeric: boolean;
  position: number;
}

/** A part, an accessory (filter, TPU feeder, hub…) or an AMS (spec equipment-wear §2). */
export type SparePartKind = 'part' | 'accessory' | 'ams';
/** What a life is counted in: the printer's printing hours, prints, or grams of filament. */
export type WearBasis = 'hours' | 'prints' | 'grams';

export interface SparePartGroup {
  id: number;
  name: string;
  unit: string;
  /** A part that is installed in a printer (a hotend) rather than used up. */
  installable: boolean;
  kind: SparePartKind;
  /** Null: the group counts no life. */
  wear_basis: WearBasis | null;
  is_archived: boolean;
  item_count: number;
  characteristics: SparePartCharacteristic[];
}

export interface SparePartItem {
  id: number;
  group_id: number;
  group_name: string;
  unit: string;
  installable: boolean;
  /** Group, manufacturer and values, as the server composes it. */
  name: string;
  kind: SparePartKind;
  wear_basis: WearBasis | null;
  /** A new one's life in `wear_basis`; null = none set. */
  life_units: number | null;
  /** Depreciated on its own («окремо»); otherwise its price goes to what it is installed on. */
  depreciate_separately: boolean;
  manufacturer: string;
  values: Array<{ characteristic_id: number; characteristic_name: string; value: string }>;
  /** The printer models it fits; empty = universal. */
  models: string[];
  universal: boolean;
  /** Fits the printer model the list was asked for. */
  compatible: boolean;
  part_number: string | null;
  purchase_url: string | null;
  shelf_location: string | null;
  min_quantity: number | null;
  note: string | null;
  is_archived: boolean;
}

export interface SparePartGroupCreate {
  name: string;
  unit?: string;
  installable?: boolean;
  kind?: SparePartKind;
  wear_basis?: WearBasis | null;
  characteristics?: Array<{ name: string; numeric?: boolean }>;
}

export interface SparePartGroupUpdate {
  name?: string;
  unit?: string;
  installable?: boolean;
  kind?: SparePartKind;
  /** Null takes the basis away (refused 409 `wear_basis_in_use` once something was counted). */
  wear_basis?: WearBasis | null;
  is_archived?: boolean;
}

export interface SparePartCharacteristicUpdate {
  name?: string;
  numeric?: boolean;
  position?: number;
}

export interface SparePartItemCreate {
  group_id: number;
  manufacturer?: string;
  /** Characteristic id → value; an empty value is no value. */
  values?: Record<number, string>;
  models?: string[] | null;
}

/** `values` replaces the named ones (an empty one removes it); `models: []` makes it universal. */
export interface SparePartItemUpdate {
  manufacturer?: string;
  values?: Record<number, string>;
  models?: string[];
  part_number?: string | null;
  purchase_url?: string | null;
  shelf_location?: string | null;
  min_quantity?: number | null;
  note?: string | null;
  is_archived?: boolean;
  life_units?: number | null;
  depreciate_separately?: boolean;
}

export interface SparePartItemQuery {
  group_id?: number;
  printer_model?: string;
  q?: string;
  include_archived?: boolean;
}

// -- the spare-parts stock (stage B): batches, instances, acts, installations --

/** `?a=1&b=x` of the set values (undefined, null and '' are left out), or ''. */
function queryString(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}

/** A catalog item with what is in stock: `new` (a quantity, whole for an installable item), `used` instances, the value. */
export interface SparePartStockRow extends SparePartItem {
  new: number;
  used: number;
  /** What is left of each batch at its price. */
  value: number;
  /** A minimum above zero and less left than it. */
  below_min: boolean;
}

export interface SparePartStockPage {
  items: SparePartStockRow[];
  total: number;
}

export interface SparePartStockQuery {
  group_id?: number;
  q?: string;
  below_min?: boolean;
  printer_model?: string;
  include_archived?: boolean;
  limit?: number;
  offset?: number;
}

/** The menu's badge and the stock tab's header. */
export interface SparePartStockSummary {
  value: number;
  used_count: number;
  below_minimum: number;
}

export interface SparePartBatch {
  id: number;
  received_at: string;
  quantity_received: number;
  quantity_remaining: number;
  unit_price: number;
  act_id: number;
  act_code: string;
  act_kind: SparePartActKind;
  supplier: string | null;
}

export type SparePartInstanceState = 'new' | 'installed' | 'used' | 'retired';

/** One unit of an installable item (`SI-0007`); the printer it is on only inside the caller's scope. */
export interface SparePartInstance {
  id: number;
  code: string;
  label: string | null;
  state: SparePartInstanceState;
  shelf_location: string | null;
  prior_hours: number;
  batch_id: number | null;
  serial?: string | null;
  /** Its price went to what it was installed on: it never takes a valuation of its own. */
  price_to_carrier?: boolean;
  /** The accessory a part is in, when it stands where the caller may look. */
  carrier_code?: string | null;
  installation_id: number | null;
  printer_id: number | null;
  printer_name: string | null;
  place: string | null;
  hours: number;
}

/** A consumable's last replacement on a printer (`GET /spare-parts/last-repairs`). */
export interface SparePartLastRepair {
  group_id: number;
  group_name: string;
  item_id: number;
  item_name: string;
  occurred_at: string;
  act_id: number;
  act_code: string;
  quantity: number;
  unit: string;
}

/** An installable item's service life: the parts worn out on a printer, their mean hours, the parts on printers now. */
export interface SparePartLife {
  retired: number;
  mean_hours: number | null;
  on_printers: number;
}

export interface SparePartLifeRow extends SparePartItem, SparePartLife {}

/** A printer's, an accessory's or a part's standing against its own life (spec equipment-wear §6). */
export interface LifeRow {
  subject: { kind: 'printer' | 'instance'; id: number };
  label: string;
  printer_id: number | null;
  basis: WearBasis;
  used: number | null;
  life: number | null;
  left: number | null;
  level: 'ok' | 'soon' | 'due';
  /** A price waits on it for a life or a valuation. */
  needs_action: boolean;
  pending_amount: number | null;
  /** The waiting prices behind `pending_amount`, oldest first. */
  pending_ids: number[];
}

export interface SparePartLifePage {
  items: SparePartLifeRow[];
  total: number;
  /** Every printer, accessory and part on the caller's printers (and the shelf) against its life. */
  subjects?: LifeRow[];
}

export interface SparePartLifeQuery {
  group_id?: number;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface SparePartItemStock {
  item: SparePartItem;
  new: number;
  used: number;
  value: number;
  below_min: boolean;
  /** The inventory's default price for a surplus. */
  last_receipt_price: number | null;
  batches: SparePartBatch[];
  instances: SparePartInstance[];
  life: SparePartLife;
}

export type SparePartActKind =
  | 'receipt'
  | 'install'
  | 'return'
  | 'retire'
  | 'repair'
  | 'issue'
  | 'loss'
  | 'inventory'
  | 'before_tracking'
  | 'reversal';

/** An act of the stock (`SA-0042`): never edited, corrected by a reversal. */
export interface SparePartAct {
  id: number;
  code: string;
  kind: SparePartActKind;
  occurred_at: string;
  created_at: string;
  printer_id: number | null;
  printer_name: string;
  downtime_record_id: number | null;
  reverses_act_id: number | null;
  reverses_code: string | null;
  reversed_by_id: number | null;
  reversed_by_code: string | null;
  supplier: string | null;
  recipient: string | null;
  note: string | null;
  created_by_user_id: number | null;
  created_by_name: string | null;
  /** The signed change of the stock's value; null when no line carries money. */
  amount: number | null;
  item_names: string[];
  /** A move — a part put on this act's printer from another one. */
  moved: boolean;
  /** The printer a move came from; null when the act is no move or that printer is outside the caller's printers. */
  moved_from: string | null;
}

export interface SparePartActLine {
  id: number;
  item_id: number;
  item_name: string;
  unit: string;
  batch_id: number | null;
  batch_received_at: string | null;
  instance_id: number | null;
  instance_code: string | null;
  condition: 'new' | 'used' | null;
  /** Signed: what came in is positive, what went out negative. */
  quantity: number;
  amount: number | null;
}

export interface SparePartActDetail extends SparePartAct {
  lines: SparePartActLine[];
  /** Whether a reversal would be taken now — the server's rule, its effect still there to undo. */
  reversible: boolean;
}

/** A line of an act linked to a downtime record, with its act. */
export interface SparePartRecordLine extends SparePartActLine {
  act_id: number;
  act_code: string;
  act_kind: SparePartActKind;
  occurred_at: string;
  reversed: boolean;
}

export interface SparePartActPage {
  items: SparePartAct[];
  total: number;
}

export interface SparePartActQuery {
  kind?: SparePartActKind;
  item_id?: number;
  printer_id?: number;
  downtime_record_id?: number;
  since?: string;
  until?: string;
  q?: string;
  limit?: number;
  offset?: number;
}

/** What a write answers: the acts it wrote (an install that replaces a part writes two). */
export interface SparePartActsWritten {
  acts: SparePartAct[];
}

export interface SparePartReceipt {
  occurred_at?: string | null;
  supplier?: string | null;
  note?: string | null;
  /** An accessory's line may name its serials, one per unit. */
  lines: Array<{ item_id: number; quantity: number; unit_price: number; serials?: string[] }>;
}

export interface SparePartWriteOff {
  kind: 'repair' | 'issue' | 'loss';
  note?: string | null;
  recipient?: string | null;
  printer_id?: number | null;
  downtime_record_id?: number | null;
  /** A consumable by `quantity`, an installable item by its `instance_ids`. */
  lines: Array<{ item_id: number; quantity?: number; instance_ids?: number[] }>;
}

/** `expected` is what the dialog showed; a stock changed since refuses the count (409 `stock_changed`). */
export interface SparePartCountLine {
  item_id: number;
  expected?: number;
  counted?: number;
  missing_instance_ids?: number[];
  surplus?: number;
  unit_price?: number | null;
}

export interface SparePartInventory {
  note?: string | null;
  lines: SparePartCountLine[];
}

/** Where a removed part goes — chosen by the person, never assumed. */
export interface SparePartDestination {
  kind: 'stock' | 'printer' | 'retired';
  printer_id?: number | null;
  place?: string | null;
  reason?: string | null;
  shelf_location?: string | null;
  /** Retired: its remainder written off as a loss, reaching no print. */
  as_loss?: boolean;
}

/** A new part oldest batch first (no `instance_id`), a used one by id. */
export interface SparePartInstall {
  /** Null with `carrier_instance_id`: a part into an accessory. */
  printer_id: number | null;
  carrier_instance_id?: number | null;
  /** An AMS's unit on the printer. */
  ams_unit?: number | null;
  /** `extruder:<n>` or `rack:<n>`. */
  nozzle?: string | null;
  item_id: number;
  instance_id?: number | null;
  place?: string | null;
  downtime_record_id?: number | null;
  replace?: { installation_id: number; destination: SparePartDestination } | null;
}

export interface SparePartBeforeTracking {
  printer_id: number;
  item_id: number;
  /** Null: today, at the server's now. */
  installed_at: string | null;
  hours_at_install?: number | null;
  prior_hours?: number;
  place?: string | null;
  label?: string | null;
  serial?: string | null;
}

/** What an installation will do with the price it takes out of the stock. */
export interface SparePartInstallPreview {
  route: 'carrier' | 'own' | 'no_life' | 'none';
  carrier: { kind: 'printer' | 'instance'; id: number; label: string } | null;
  amount: number | null;
}

/** A printer's marks from its module report: serials another printer names, serials the stock lacks. */
export interface AccessoryMarks {
  conflicts: string[];
  unaccounted: string[];
}

export interface InstanceValuationRow {
  id: number;
  kind: 'commission' | 'revaluation' | 'addition' | 'removal';
  recorded_at: string;
  /** The instance's counter at the record, in its basis. */
  anchor: number;
  new_price: number | null;
  full_life: number | null;
  worked: number | null;
  paid_price: number | null;
  residual_value: number;
  remaining_life: number;
  amount: number | null;
  note: string | null;
  created_by_name: string | null;
  deletable: boolean;
}

/** An accessory's or a part's valuation in its own basis (spec equipment-wear §4). */
export interface InstanceValuation {
  instance_id: number;
  code: string;
  /** Null: its group counts no life, so it cannot be valued. */
  basis: WearBasis | null;
  usage: number;
  price_to_carrier: boolean;
  /** Its own price waiting on a carrier. */
  pending_amount: number | null;
  standing: {
    valuation_id: number;
    rate: number;
    residual_now: number;
    remaining_now: number;
    used_since: number;
    fully_depreciated: boolean;
  } | null;
  /** Newest first. */
  valuations: InstanceValuationRow[];
}

export interface InstanceCommission {
  new_price: number;
  full_life: number;
  worked: number | null;
  paid_price: number | null;
  note: string | null;
  /** Its waiting price is let go in the same transaction. */
  discard_pending?: boolean;
}

export interface InstanceRevaluation {
  residual_value: number;
  remaining_life: number;
  note: string | null;
}

export interface SparePartInstallation {
  id: number;
  instance_id: number;
  instance_code: string;
  label: string | null;
  item: SparePartItem;
  printer_id: number | null;
  printer_name: string;
  place: string | null;
  installed_at: string;
  hours_at_install: number | null;
  install_act_id: number | null;
  downtime_record_id: number | null;
  removed_at: string | null;
  hours_at_removal: number | null;
  removal_code: 'replaced' | 'printer_deleted' | 'reversed' | 'reported_elsewhere' | 'not_reported' | null;
  removal_reason: string | null;
  /** The hours of this installation. */
  hours_here: number;
  /** The part's hours: before tracking plus every installation. */
  hours_total: number;
  /** At the place the list was asked about — the install form's «replaced» mark. */
  same_place: boolean;
  serial?: string | null;
  /** The accessory it is in; null on a printer. */
  carrier_instance_id?: number | null;
  ams_unit?: number | null;
  nozzle?: string | null;
}

export interface SparePartInstallationQuery {
  printer_id?: number;
  /** The parts in that accessory. */
  carrier_instance_id?: number;
  instance_id?: number;
  current?: boolean;
  group_id?: number;
  place?: string;
}

// External Links (sidebar)
export type ExternalLinkNavGroup = 'operations' | 'workshop' | 'resources' | 'care' | 'system' | 'external';

export interface ExternalLink {
  id: number;
  name: string;
  url: string;
  icon: string;
  open_in_new_tab: boolean;
  custom_icon: string | null;
  nav_group: ExternalLinkNavGroup;
  sort_order: number;
  created_at: string;
  updated_at: string;
  /** Count reported by the app the link points to, while it keeps reporting (N45). */
  badge_count?: number | null;
  /** The level the app gave that count (m291): the sidebar colours it green, yellow or red. */
  badge_level?: 'info' | 'warning' | 'error' | null;
}

export interface ExternalLinkCreate {
  name: string;
  url: string;
  icon: string;
  open_in_new_tab?: boolean;
  nav_group?: ExternalLinkNavGroup;
}

export interface ExternalLinkUpdate {
  name?: string;
  url?: string;
  icon?: string;
  open_in_new_tab?: boolean;
  nav_group?: ExternalLinkNavGroup;
}

// Permission type - all available permissions
export type Permission =
  | 'printers:read' | 'printers:create' | 'printers:update' | 'printers:delete' | 'printers:control' | 'printers:files' | 'printers:ams_rfid' | 'printers:clear_plate' | 'printers:options'
  | 'archives:read' | 'archives:read_own' | 'archives:read_all' | 'archives:create'
  | 'archives:update_own' | 'archives:update_all' | 'archives:delete_own' | 'archives:delete_all'
  | 'archives:reprint_own' | 'archives:reprint_all'
  | 'queue:read' | 'queue:read_own' | 'queue:read_all' | 'queue:create'
  | 'queue:update_own' | 'queue:update_all' | 'queue:delete_own' | 'queue:delete_all'
  | 'queue:reorder'
  | 'library:read' | 'library:read_own' | 'library:read_all' | 'library:upload'
  | 'library:update_own' | 'library:update_all' | 'library:delete_own' | 'library:delete_all'
  | 'library:purge' | 'archives:purge' | 'library:notes_write'
  | 'orders:read' | 'orders:create' | 'orders:update' | 'orders:delete' | 'orders:file_prints'
  | 'products:read' | 'products:create' | 'products:update' | 'products:delete'
  | 'customers:read' | 'customers:create' | 'customers:update' | 'customers:delete'
  | 'stock:read' | 'stock:move' | 'stock:adjust'
  | 'inventory:read' | 'inventory:create' | 'inventory:update' | 'inventory:delete' | 'inventory:view_assignments'
  | 'inventory:forecast_read' | 'inventory:forecast_write'
  | 'smart_plugs:read' | 'smart_plugs:create' | 'smart_plugs:update' | 'smart_plugs:delete' | 'smart_plugs:control'
  | 'smart_sensors:read' | 'smart_sensors:create' | 'smart_sensors:update' | 'smart_sensors:delete'
  | 'label_templates:read' | 'label_templates:write'
  | 'label_devices:read' | 'label_devices:poll' | 'label_devices:manage' | 'label_jobs:create'
  | 'camera:view'
  | 'maintenance:read' | 'maintenance:create' | 'maintenance:update' | 'maintenance:delete'
  | 'spare_parts:read' | 'spare_parts:update' | 'spare_parts:manage'
  | 'kprofiles:read' | 'kprofiles:create' | 'kprofiles:update' | 'kprofiles:delete'
  | 'notifications:read' | 'notifications:create' | 'notifications:update' | 'notifications:delete' | 'notifications:user_email' | 'notifications:inbox'
  | 'notification_templates:read' | 'notification_templates:update'
  | 'external_links:read' | 'external_links:create' | 'external_links:update' | 'external_links:delete'
  | 'discovery:scan'
  | 'firmware:read' | 'firmware:update'
  | 'ams_history:read'
  | 'stats:read' | 'stats:filter_by_user'
  | 'printer_sensor_history:read'
  | 'system:read'
  | 'farm:resume'
  | 'settings:read' | 'settings:update' | 'settings:backup' | 'settings:restore'
  | 'git:backup' | 'git:restore'
  | 'cloud:auth' | 'orca_cloud:auth' | 'threedfp:auth' | 'drukarmy:auth' | 'cloud_link:manage'
  | 'makerworld:view' | 'makerworld:import'
  | 'manyfold:view' | 'manyfold:import'
  | 'api_keys:read' | 'api_keys:create' | 'api_keys:update' | 'api_keys:delete'
  | 'users:read' | 'users:read_slim' | 'users:create' | 'users:update' | 'users:delete'
  | 'groups:read' | 'groups:create' | 'groups:update' | 'groups:delete'
  | 'pipelines:read' | 'pipelines:write'
  | 'websocket:connect';

// Group types
export interface GroupBrief {
  id: number;
  name: string;
}

export interface Group {
  id: number;
  name: string;
  description: string | null;
  permissions: Permission[];
  is_system: boolean;
  user_count: number;
  /** N62: the group limits its members to these printers and locations (with every location below). */
  restrict_printers: boolean;
  printer_ids: number[];
  location_ids: number[];
  /** N52: the group limits its members to the filaments its rules allow (or don't block). */
  restrict_filaments: boolean;
  filament_rule_mode: FilamentRuleMode;
  filament_rules: FilamentRule[];
  created_at: string;
  updated_at: string;
}

/** N52: a group's filament rule — a material ("PETG") or a slicer filament id ("GFG03"). */
export interface FilamentRule {
  match: 'material' | 'filament_id';
  value: string;
}

export type FilamentRuleMode = 'allow' | 'block';

export interface GroupDetail extends Group {
  users: Array<{ id: number; username: string; is_active: boolean }>;
}

export interface GroupCreate {
  name: string;
  description?: string;
  permissions: Permission[];
  restrict_printers?: boolean;
  printer_ids?: number[];
  location_ids?: number[];
  restrict_filaments?: boolean;
  filament_rule_mode?: FilamentRuleMode;
  filament_rules?: FilamentRule[];
}

export interface GroupUpdate {
  name?: string;
  description?: string;
  permissions?: Permission[];
  /** N62. Leave out to keep; a list replaces the whole set. */
  restrict_printers?: boolean;
  printer_ids?: number[];
  location_ids?: number[];
  /** N52. Leave out to keep; a list replaces the whole set of rules. */
  restrict_filaments?: boolean;
  filament_rule_mode?: FilamentRuleMode;
  filament_rules?: FilamentRule[];
}

/** N62: who reaches one printer — every limited group that reaches it, and how. */
export interface PrinterAccess {
  printer_id: number;
  /** Groups without a limit — every group of permissions — reach every printer. */
  groups: Array<{ id: number; name: string; picked: boolean; location_ids: number[] }>;
}

export interface PermissionInfo {
  value: Permission;
  label: string;
}

export interface PermissionCategory {
  name: string;
  permissions: PermissionInfo[];
}

export interface PermissionsListResponse {
  categories: PermissionCategory[];
  all_permissions: Permission[];
}

// User email notification preferences
export interface UserEmailPreferences {
  notify_print_start: boolean;
  notify_print_complete: boolean;
  notify_print_failed: boolean;
  notify_print_stopped: boolean;
}

// In-app inbox (spec: notification-center)
export type InboxSeverity = 'info' | 'warning' | 'error';

export interface InboxItem {
  id: number;
  event_type: string;
  severity: InboxSeverity;
  group: string;
  title: string;
  message: string;
  printer_id: number | null;
  printer_name: string | null;
  extra_data: Record<string, unknown> | null;
  created_at: string;
  read_at: string | null;
}

/** The unread total and, of it, the warnings and the errors – the sidebar colours its count by them. */
export interface InboxUnreadCount {
  unread_count: number;
  unread_warning?: number;
  unread_error?: number;
}

export interface InboxListResponse {
  items: InboxItem[];
  /** The WHOLE inbox's unread count — it feeds the sidebar badge, not this page. */
  unread_count: number;
  /** Meta named as Archives and Inventory name theirs, so `PaginationBar` reads it directly. */
  total: number;
  current_page: number;
  per_page: number;
  last_page: number;
}

/** The ONE filter shape. The list reads it, and so do read-all and clear — the
 *  same filter decides what is shown, what is marked read and what is DELETED. */
export interface InboxFilters {
  unread_only?: boolean;
  severity?: InboxSeverity;
  printer_id?: number;
  event_type?: string;
  /** ISO string in **UTC** — build it with `Date#toISOString()`, never a local
   *  `toString()`/`toLocaleString()` slice. The backend converts an
   *  offset-bearing value correctly, but a local time carrying NO offset is
   *  read as UTC and silently shifts the window — and this same value decides
   *  what read-all marks and what clear deletes. */
  since?: string;
}

export interface InboxSubscriptionEvent {
  event_type: string;
  severity: InboxSeverity;
  group: string;
  subscribed: boolean;
}

export interface InboxSubscriptions {
  is_default: boolean;
  events: InboxSubscriptionEvent[];
}

// Per-(user, printer-model) saved PrintModal toggles. Lives on the
// `print_options_preferences` table. Read on modal open / model change,
// PUT on submit (direct print, queue add, auto-queue add).
export interface PrintOptionsPreferenceData {
  print_options: {
    bed_levelling: CalibrationMode;
    flow_cali: CalibrationMode;
    layer_inspect: boolean;
    timelapse: boolean;
    mesh_mode_fast_check: boolean;
    gcode_injection: boolean;
    nozzle_offset_cali: CalibrationMode;  // Dual-nozzle printers only (#1682)
    // Per-item preheat / heat-soak override (#1468). 'inherit' follows the
    // global Settings → Printing toggle; 'on'/'off' force it. Target override
    // (°C, 0–60) bypasses the per-filament-type chamber derivation; null keeps it.
    preheat_override: 'inherit' | 'on' | 'off';
    preheat_chamber_target_override: number | null;
  };
  // Which macros the operator turns OFF for this model. Stored as the
  // exception list, not the selection: a macro created after this preference
  // was saved is then ticked by default instead of invisible until noticed.
  //
  // Optional because absent already means what it should — nothing deselected,
  // everything ticked — which is exactly the state of every preference saved
  // before this existed, and of the panels that build a blob without it.
  event_macros?: { deselected_ids: number[] };
  swap_macros: {
    execute: boolean;
    events: string[];
  };
}

export interface PrintOptionsPreferenceResponse {
  printer_model: string;
  options: PrintOptionsPreferenceData;
  updated_at: string;
}

// Admin list entry — preference + the user it belongs to. Returned by
// the cross-user list endpoint that powers the Settings → Print → Saved
// Profiles widget.
export interface PrintOptionsPreferenceAdminEntry {
  user_id: number;
  username: string;
  printer_model: string;
  options: PrintOptionsPreferenceData;
  updated_at: string;
}

export interface PrintOptionsPreferenceCopyRequest {
  src_user_id: number;
  src_printer_model: string;
  dst_user_id: number;
  // Defaults to src_printer_model server-side when omitted.
  dst_printer_model?: string;
}

// Auth types
export interface LoginRequest {
  username: string;
  password: string;
  // Sliding-session: when true the refresh token cookie gets Max-Age=30d and
  // the backing DB row lives that long; when false (default) the cookie is
  // session-scoped and the DB row caps at 12h (§18.14).
  remember_me?: boolean;
}

export interface LoginResponse {
  access_token?: string;
  token_type?: string;
  user?: UserResponse;
  /** Set when 2FA verification is required before a full token is issued. */
  requires_2fa?: boolean;
  pre_auth_token?: string;
  two_fa_methods?: string[];
}

// 2FA / MFA interfaces (§18.1)
export interface TwoFAStatus {
  totp_enabled: boolean;
  email_otp_enabled: boolean;
  backup_codes_remaining: number;
}

export interface TOTPSetupResponse {
  secret: string;
  qr_code_b64: string;
  issuer: string;
}

export interface TOTPEnableResponse {
  message: string;
  backup_codes: string[];
}

export interface BackupCodesResponse {
  backup_codes: string[];
  message: string;
}

export interface TwoFAVerifyRequest {
  pre_auth_token: string;
  code: string;
  method: 'totp' | 'email' | 'backup';
  // Propagated from the step-1 Remember-me checkbox so the sliding-session
  // refresh cookie issued on successful 2FA matches the user's choice
  // (§18.14). Default false.
  remember_me?: boolean;
}

// Public login projection; administration-only fields never enter this DTO.
export interface OIDCLoginProvider {
  id: number;
  name: string;
  has_icon: boolean;
  is_autologin: boolean;
}

// OIDC administration interfaces (§18.2)
export interface OIDCProvider {
  client_secret_configured?: boolean;
  id: number;
  name: string;
  issuer_url: string;
  client_id: string;
  scopes: string;
  is_enabled: boolean;
  auto_create_users: boolean;
  auto_link_existing_accounts: boolean;
  /** JWT claim used as email identity. "email" (default) or e.g. "preferred_username"/"upn" for Azure Entra ID. */
  email_claim: string;
  /** Only consulted when email_claim === "email". Set false for legacy IdPs that never send email_verified. */
  require_email_verified: boolean;
  icon_url?: string | null;
  /** True iff the backend has cached image bytes for this provider. Drives
   *  whether the SPA renders ``<img src="/api/v1/auth/oidc/providers/{id}/icon">``
   *  or a fallback icon. */
  has_icon: boolean;
  /** Operator-configurable default group for auto-created OIDC users (#1173).
   *  null → callback falls back to "Viewers". */
  default_group_id?: number | null;
  // #1589: when true, the LoginPage redirects unauthenticated visitors
  // straight to this provider on mount. At most one provider may carry this.
  is_autologin: boolean;
  /** Keep an autologin sign-in past the tab (upstream #4082). */
  autologin_remember?: boolean;
  // #2593: declared by BAMDUDE_OIDC_* and rewritten on every boot. The row is
  // read-only here and the API answers 409 to any write — the environment is
  // not visible to the browser, so the server has to say so.
  is_env_managed?: boolean;
  /** N07: the ID-token claim with the IdP groups (default "groups"). */
  group_claim?: string;
  /** N07: IdP group → BamDude group id; null when the stored mapping is damaged. */
  group_mapping?: Record<string, number> | null;
  /** N07: the stored mapping is damaged — OIDC sign-in is refused until it is replaced. */
  group_mapping_invalid?: boolean;
}

export interface OIDCProviderCreate {
  name: string;
  issuer_url: string;
  client_id: string;
  client_secret: string;
  secret_actions?: Record<'client_secret', 'keep' | 'clear' | 'replace'>;
  scopes?: string;
  is_enabled?: boolean;
  auto_create_users?: boolean;
  auto_link_existing_accounts?: boolean;
  email_claim?: string;
  require_email_verified?: boolean;
  icon_url?: string | null;
  default_group_id?: number | null;
  is_autologin?: boolean;  // #1589
  autologin_remember?: boolean;
  group_claim?: string;
  /** Omitted: the stored mapping stays as it is (a damaged one included); {} turns sync off. */
  group_mapping?: Record<string, number>;
}

export interface OIDCLink {
  id: number;
  provider_id: number;
  provider_name: string;
  provider_email?: string | null;
  created_at: string;
}

export interface UserResponse {
  id: number;
  username: string;
  email?: string;
  role: string;  // Deprecated, kept for backward compatibility
  is_active: boolean;
  is_admin: boolean;  // Computed from role and group membership
  auth_source: string;  // "local" or "ldap"
  groups: GroupBrief[];
  permissions: Permission[];  // All permissions from groups
  /** N62: limited to some printers by a group (a key: by its list or its owner). */
  printers_restricted?: boolean;
  created_at: string;
}

/** Just enough to resolve a user id to a display name (`GET /users/slim`).
 *
 * ⚠️ Deliberately narrower than `UserResponse`, and that narrowness is the
 * contract: the full listing is admin-gated because it carries emails, roles,
 * group membership and permission sets, while this one is reachable by anyone
 * who may read status. Prefer it wherever only a name is rendered.
 */
export interface UserSlim {
  id: number;
  username: string;
}

/** One match from GET /auth/ldap/search — surfaced in the admin UI when
 *  the admin manually onboards LDAP users (upstream Bambuddy #1298). */
export interface LDAPSearchResult {
  username: string;
  email: string | null;
  display_name: string | null;
  dn: string;
  already_provisioned: boolean;
}

export interface UserCreate {
  username: string;
  password?: string;  // Optional when advanced auth is enabled
  email?: string;
  role: string;
  group_ids?: number[];
}

export interface UserUpdate {
  username?: string;
  password?: string;
  email?: string;
  role?: string;
  is_active?: boolean;
  group_ids?: number[];
}

export interface SetupRequest {
  admin_username: string;
  admin_password: string;
  admin_email?: string;
}

export interface ForgotPasswordRequest {
  email: string;
}

export interface ForgotPasswordResponse {
  message: string;
}

export interface ResetPasswordRequest {
  user_id: number;
}

export interface ResetPasswordResponse {
  message: string;
}

export interface SMTPSettings {
  smtp_password_configured?: boolean;
  secret_actions?: Record<string, SecretAction>;
  smtp_host: string;
  smtp_port: number;
  smtp_username?: string;
  smtp_password?: string;
  smtp_security: 'starttls' | 'ssl' | 'none';
  smtp_auth_enabled: boolean;
  smtp_from_email: string;
  smtp_from_name: string;
}

export interface TestSMTPRequest {
  test_recipient: string;
  settings?: SMTPSettings;
}

export interface TestSMTPResponse {
  success: boolean;
  message: string;
}

export interface AdvancedAuthStatus {
  advanced_auth_enabled: boolean;
  smtp_configured: boolean;
  // Whether self-service password recovery can actually work here: SMTP is
  // configured AND local login is on. The server owns this rule (see
  // `is_password_reset_available`) so the offer on the login page and the
  // answer from /auth/forgot-password cannot disagree — they did, and the link
  // promised an e-mail the API refused to send.
  password_reset_available: boolean;
  // #1589: false hides the username/password form on the LoginPage; the env
  // var BAMDUDE_LOCAL_LOGIN=true on the server flips this back to true so the
  // recovery path remains visible.
  local_login_enabled: boolean;
  // #1589: when set, LoginPage redirects to this provider's authorize URL on
  // mount unless ?fallback=local is in the URL or the redirect times out.
  autologin_provider_id: number | null;
  /** An autologin sign-in is kept like a ticked Remember Me (upstream #4082). */
  autologin_remember?: boolean;
}

export interface LDAPStatus {
  ldap_enabled: boolean;
  ldap_configured: boolean;
}

export interface LDAPTestResponse {
  success: boolean;
  message: string;
  error?: 'starttls_refused' | 'tls_failed' | 'bind_failed' | 'connection_failed' |
    'search_failed' | 'groups_incomplete' | 'configuration_failed';
}

export interface SetupResponse {
  admin_created: boolean;
  access_token: string;
  token_type: string;
  user: UserResponse;
}

export interface AuthStatus {
  /**
   * Legacy field. Kept for backward compatibility with older clients; the
   * opt-in auth mode has been removed and the backend always returns ``true``.
   */
  auth_enabled: boolean;
  requires_setup: boolean;
}

export interface EncryptionRowCounts {
  oidc_providers: number;
  user_totp: number;
}

export interface EncryptionStatus {
  key_configured: boolean;
  key_source: 'env' | 'file' | 'generated' | 'none';
  legacy_plaintext_rows: EncryptionRowCounts;
  encrypted_rows: EncryptionRowCounts;
  decryption_broken: boolean;
  migration_error_count: number;
}

// AMS Settings dialog (BS port). Mirrors backend/app/schemas/ams_settings.py.
export interface AmsSystemSettingState {
  insertion_update: boolean | null;
  power_on_update: boolean | null;
  remain_capacity: boolean | null;
  auto_switch_filament: boolean | null;
  air_print_detect: boolean | null;
  firmware_idx_run: number | null;
  firmware_idx_sel: number | null;
  /** A reflash is in progress — the picker is hidden while this holds. */
  firmware_switching: boolean;
}

export interface AmsSystemSettingSupports {
  insertion_update: boolean;
  power_on_update: boolean;
  remain_capacity: boolean;
  auto_switch_filament: boolean;
  air_print_detect: boolean;
  firmware_switch: boolean;
  reorder: boolean;
}

export interface AmsSettingsUnitInfo {
  ams_id: number;
  label: string;
}

/**
 * One switchable AMS firmware, as the device reported it. `idx` is the
 * device's own id and `label` its own name — never ours to invent, because an
 * id paired with the wrong label reflashes the AMS into the other personality.
 */
export interface AmsSettingsFirmwareOption {
  idx: number;
  label: string;
  version?: string | null;
}

export interface AmsSettingsGetResponse {
  state: AmsSystemSettingState;
  supports: AmsSystemSettingSupports;
  ams_units: AmsSettingsUnitInfo[];
  firmware_options: AmsSettingsFirmwareOption[];
}

export type AmsSettingsPostBody =
  | { action: 'user_setting'; startup_read_option: boolean; tray_read_option: boolean; calibrate_remain_flag: boolean }
  | { action: 'auto_switch_filament'; enabled: boolean }
  | { action: 'air_print_detect'; enabled: boolean }
  | { action: 'calibrate'; ams_id: number }
  | { action: 'firmware_switch'; firmware_idx: number }
  | { action: 'reorder' };

export interface AmsSettingsPostResponse {
  ok: boolean;
  sequence_id: string | null;
}

// Printer Settings dialog. Mirrors backend/app/schemas/printer_settings.py.
export interface AiDetectorStateOut {
  enabled: boolean | null;
  sensitivity: string | null;
}

export interface PrintOptionsState {
  auto_recovery: boolean | null;
  sound: boolean | null;
  filament_tangle: boolean | null;
  nozzle_blob: boolean | null;
  save_remote_to_storage: number | null;
  purify_air: number | null;
  open_door: number | null;
  plate_type: boolean | null;
  plate_align: boolean | null;
  plate_mark: boolean | null;
  snapshot: boolean | null;
  fod_check: boolean | null;
  displacement_detection: boolean | null;
  nozzle_blob_v2: number | null;
  air_print_nonvisual: boolean | null;
  spaghetti_detector: AiDetectorStateOut;
  pileup_detector: AiDetectorStateOut;
  nozzleclumping_detector: AiDetectorStateOut;
  airprinting_detector: AiDetectorStateOut;
  first_layer_inspector: AiDetectorStateOut;
  ai_monitoring: AiDetectorStateOut;
}

export interface PrinterPartsState {
  nozzles: { id: number; type: string | null; diameter: number | null; flow_type: string | null }[];
}

export interface PrinterSettingsSupports {
  spaghetti_detector: boolean;
  pileup_detector: boolean;
  nozzleclumping_detector: boolean;
  airprinting_detector: boolean;
  first_layer_inspector: boolean;
  ai_monitoring: boolean;
  filament_tangle: boolean;
  nozzle_blob: boolean;
  smart_nozzle_blob: boolean;
  fod_check: boolean;
  displacement_detection: boolean;
  air_print_nonvisual: boolean;
  ai_monitoring_legacy: boolean;
  open_door_check: boolean;
  purify_air: boolean;
  auto_recovery: boolean;
  sound: boolean;
  save_remote_to_storage: boolean;
  snapshot: boolean;
  plate_type: boolean;
  plate_align: boolean;
  plate_mark: boolean;
  parts_editable: boolean;
  parts_dual: boolean;
  safety_tab: boolean;
  idle_heating: boolean;
}

export interface AddonInfo {
  name: string;
  display_name: string;
  category: string;
  image_key: string;
  hw_ver: string | null;
  sw_ver: string | null;
  serial: string | null;
}

export interface PrinterSettingsGetResponse {
  print_options: PrintOptionsState;
  parts: PrinterPartsState;
  supports: PrinterSettingsSupports;
  addons: AddonInfo[];
  safety: SafetyState;
}

export interface SafetyState {
  open_door: number | null;    // 0 disable / 1 notification / 2 pause
  idle_heating: number | null; // 0 off / 1 on / 2 unavailable (read-only)
}

export type PrinterSettingsPostBody =
  | { action: 'print_option_bool';
      key: 'auto_recovery' | 'sound' | 'filament_tangle' | 'nozzle_blob' | 'plate_type' | 'plate_align' | 'plate_mark' | 'air_print_nonvisual';
      enabled: boolean }
  | { action: 'print_option_int';
      key: 'save_remote_to_storage' | 'purify_air' | 'nozzle_blob_v2';
      value: number }
  | { action: 'xcam_control';
      module: 'first_layer_inspector' | 'spaghetti_detector' | 'purgechutepileup_detector'
            | 'nozzleclumping_detector' | 'airprinting_detector' | 'fod_check'
            | 'displacement_detection' | 'ai_monitoring';
      enabled: boolean;
      sensitivity: 'low' | 'medium' | 'high' | null }
  | { action: 'camera_snapshot'; enabled: boolean }
  | { action: 'safety_open_door'; value: number }
  | { action: 'safety_idle_heating'; enabled: boolean }
  | { action: 'set_nozzle'; nozzle_id: number; type: string; diameter: number; flow_type: string };

export interface PrinterSettingsPostResponse {
  ok: boolean;
  sequence_id: string | null;
}

// ---------- Filament Calibration (m062 / Plan 2) ----------

export type CaliMode =
  | 'pa_line'
  | 'pa_pattern'
  | 'pa_tower'
  | 'auto_pa_line'
  | 'flow_rate'
  | 'temp_tower'
  | 'vol_speed_tower'
  | 'vfa_tower'
  | 'retraction_tower';

export type CaliMethod = 'auto' | 'manual';

// BambuStudio's NozzleVolumeType. ⚠️ Its numbering skips a value (E3D is 5, not
// 4), and its 4-char code spells E3D High Flow with a **B** while **E** means
// plain High Flow — the letters read backwards from what you would guess.
export type NozzleVolumeType = 'standard' | 'high_flow' | 'tpu_high_flow' | 'hybrid' | 'e3d_high_flow';

export type CalibModeState = 'disabled' | 'production';

export interface CalibCapabilities {
  pa_manual: boolean;
  flow_manual: boolean;
  temp_tower: boolean;
  vol_speed_tower: boolean;
  vfa_tower: boolean;
  retraction_tower: boolean;
  pa_auto: boolean;
  /** Bambu Studio's automatic PA method here: `auto` (the printer runs it) or `new_auto` (a sliced print it measures). */
  pa_auto_method?: 'auto' | 'new_auto' | null;
  flow_auto: boolean;
  dual_extruder: boolean;
  extruders: Array<{ id: number; name: string }>;
  nozzles: Array<{
    id: number;
    diameter: number | null;
    type: string | null;
    flow_type: string | null;
  }>;
  // Per-mode lifecycle state — key is CaliMode, value is one of
  // 'disabled' / 'production'. Server mirrors the
  // MODE_STATE registry; frontend ANDs this with the capability flags
  // above to decide whether a row is interactive.
  mode_state: Record<string, CalibModeState>;
}

export interface CalibFilamentIn {
  ams_id: number;
  slot_id: number;
  tray_id: number;
  filament_id: string;
  filament_setting_id?: string | null;
  bed_temp: number;
  nozzle_temp: number;
  max_volumetric_speed: number;
  flow_rate?: number;
  extruder_id?: number | null;
}

/** A calibration print's options — the set a regular queued print takes (PrintModal ``PrintOptions``). */
export interface CalibPrintOptions {
  bed_levelling: CalibrationMode;
  flow_cali: CalibrationMode;
  layer_inspect: boolean;
  timelapse: boolean;
  timelapse_storage: TimelapseStorage | null;
  nozzle_offset_cali: CalibrationMode;
  mesh_mode_fast_check: boolean;
  gcode_injection: boolean;
  preheat_override: 'inherit' | 'on' | 'off';
  preheat_chamber_target_override: number | null;
}

export interface StartSessionIn {
  cali_mode: CaliMode;
  method: CaliMethod;
  nozzle_diameter: number;
  nozzle_volume_type: NozzleVolumeType;
  extruder_id?: number;
  filaments: CalibFilamentIn[];
  // Preset / slicer fields. Required for
  // manual modes that route through the slicer-sidecar pipeline
  // (PA Tower and beyond); ignored by AUTO modes (AUTO_PA_LINE,
  // FLOW_RATE fire MQTT directly).
  spec?: Record<string, number | string | boolean>;
  printer_preset?: PresetRef;
  process_preset?: PresetRef;
  filament_presets?: PresetRef[];
  slicer?: 'orcaslicer' | 'bambu_studio';
  bed_type?: BedType;
  // Per-job dispatcher toggles. Same shape as PrintModal types' PrintOptions /
  // SwapMacrosOptions — the calibration backend forwards both onto the
  // resulting PrintQueueItem so the dispatcher fires swap macros / sets bed-
  // levelling / etc. just like a regular library job.
  print_options?: CalibPrintOptions;
  swap_macros?: {
    execute: boolean;
    events: Array<'swap_mode_start' | 'swap_mode_change_table'>;
  };
  /** Manual PA Line / PA Pattern: the operator's "continue anyway" to a `pa_history_full` refusal. */
  allow_full_pa_history?: boolean;
}

export interface CalibrationSessionOut {
  id: number;
  printer_id: number;
  user_id: number | null;
  cali_mode: string;
  method: string;
  nozzle_diameter: number;
  nozzle_volume_type: string;
  extruder_id: number;
  /** `printed`: an H3C / P3C calibration printed; its value is entered on the printer (no save step yet). */
  status: 'running' | 'awaiting_user_input' | 'saved' | 'printed' | 'cancelled' | 'failed';
  stage: number;
  coarse_ratio: number | null;
  parent_session_id: number | null;
  mqtt_sequence_id: string | null;
  print_queue_item_id: number | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface FilamentCalibrationOut {
  id: number;
  printer_id: number;
  filament_id: string;
  filament_setting_id: string | null;
  nozzle_diameter: number;
  nozzle_volume_type: string;
  extruder_id: number;
  pa_k_value: number | null;
  pa_n_coef: number | null;
  flow_ratio: number | null;
  // Tower-test result — VFA mm/s, Vol Speed mm³/s, Temp °C, Retraction mm
  // (unit implied by cali_mode). NULL for PA / Flow rows.
  tower_result: number | null;
  confidence: number | null;
  cali_mode: string;
  source: string;
  is_active: boolean;
  cali_idx: number | null;
  name: string;
  notes: string | null;
  nozzle_id: string | null;
  calibrated_by_user_id: number | null;
  created_at: string;
}

export interface ManualResultIn {
  best_line_index?: number;
  pa_k_value?: number;
  coarse_modifier?: number;
  skip_fine?: boolean;
  fine_modifier?: number;
  // Operator's calculated tower-test result (tower modes only) — VFA mm/s,
  // Vol Speed mm³/s. Computed by the finish-page calculator.
  tower_result?: number;
}

export interface ManualResultOut {
  saved_rows: FilamentCalibrationOut[];
  next_session_id: number | null;
}

export interface ExtrusionCaliResultOut {
  tray_id: number;
  ams_id: number;
  slot_id: number;
  extruder_id: number;
  nozzle_diameter: number;
  nozzle_volume_type: string;
  filament_id: string;
  setting_id: string;
  k_value: number;
  n_coef: number;
  confidence: number;
  nozzle_pos_id: number;
  nozzle_sn: string;
}

export interface AutoResultEditIn {
  tray_id: number;
  k_value?: number;
  n_coef?: number;
  flow_ratio?: number;
  name?: string;
  save?: boolean;
  /** Select it on its slot and make it the active row; off, it only goes to the printer's K table. */
  apply?: boolean;
}

export interface AutoResultIn {
  results: AutoResultEditIn[];
}

export interface PACalibHistoryEntryOut {
  cali_idx: number;
  name: string;
  filament_id: string;
  setting_id: string;
  nozzle_diameter: number;
  nozzle_volume_type: string;
  extruder_id: number;
  k_value: number;
  n_coef: number;
}

/** Upload a CSV to the spool import endpoint (#1576). Multipart, so it bypasses
 *  `request<T>()` (which sends JSON): the browser must set the form-data
 *  boundary itself. `dryRun` toggles preview-only vs. real import. */
async function uploadSpoolsCsv<T>(file: File, dryRun: boolean, options?: CsvImportOptions): Promise<T> {
  const form = new FormData();
  form.append('file', file);
  const headers: Record<string, string> = {};
  if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
  const params = new URLSearchParams();
  if (dryRun) params.set('dry_run', 'true');
  if (options?.encoding && options.encoding !== 'auto') params.set('encoding', options.encoding);
  if (options?.delimiter && options.delimiter !== 'auto') params.set('delimiter', options.delimiter);
  if (options?.decimal && options.decimal !== 'auto') params.set('decimal', options.decimal);
  const qs = params.toString();
  const response = await fetch(`${API_BASE}/inventory/spools/import${qs ? `?${qs}` : ''}`, {
    method: 'POST',
    headers,
    body: form,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    // detail may be a plain string or a structured {code, message} object
    // (e.g. the 413 too-large response). Surface the human message either way.
    const detail = error?.detail;
    const message = typeof detail === 'string' ? detail : detail?.message;
    throw new Error(message || `HTTP ${response.status}`);
  }
  return response.json();
}

// ── CSV import/export (#1576) ──────────────────────────────────────────────
/** Locale knobs for the CSV importer — 'auto' everywhere by default (sniffed
 *  delimiter, strict decimal-comma tolerance, UTF-8). Explicit choices exist
 *  for what auto cannot safely guess: legacy encodings and thousands-separated
 *  numbers. */
export interface CsvImportOptions {
  encoding?: 'auto' | 'utf-8' | 'windows-1251' | 'windows-1252';
  delimiter?: 'auto' | 'comma' | 'semicolon' | 'tab';
  decimal?: 'auto' | 'dot' | 'comma';
}
/** A table export's file (archive, spools): its format and, for CSV, its
 *  locale. The BOM is what makes Windows Excel read UTF-8. */
export interface TableExportOptions {
  format: 'csv' | 'xlsx';
  encoding: 'utf-8' | 'utf-8-bom';
  delimiter: 'comma' | 'semicolon' | 'tab';
  decimal: 'dot' | 'comma';
}
/** The one-time URL a browser saves an export by (`startNativeDownload`). */
export interface ExportLink {
  url: string;
  expires_in: number;
}
/** One row's outcome from the import preview / real import. */
export interface CsvImportRow {
  row_number: number;
  status: 'valid' | 'error' | 'skipped';
  /** The number the spool is created with (C32, upstream #3520); null takes the next free one. */
  keeps_id?: number | null;
  reason: string | null;
  material: string | null;
  brand: string | null;
  color_name: string | null;
  rgba: string | null;
  /** rgba/extra_colors/effect_type were filled from the Color Catalog. */
  resolved_color: boolean;
  /** The catalog match came from a different material's variant (no exact
   *  material match). Shown as a warning in the preview. */
  cross_material_color: boolean;
  /** An active spool with the same material+brand+color already exists.
   *  Informational only — the import still creates the row. */
  duplicate_of_existing: boolean;
}

/** Dry-run preview: per-row classification, no rows written. */
export interface CsvImportPreview {
  columns: string[];
  total: number;
  valid_count: number;
  error_count: number;
  skipped_count: number;
  rows: CsvImportRow[];
  warnings: string[];
}

/** Summary returned after a real (non-dry-run) import. */
export interface CsvImportResult {
  created: number;
  skipped: number;
  errors: number;
  error_rows: CsvImportRow[];
}

// API functions

export interface UsageProjectionSegment {
  start_layer: number;
  spool_id: number | null;
  spoolman_spool_id: number | null;
  consumed_g: number;
}

export interface UsageProjectionSlot {
  slot_id: number;
  type: string;
  color: string;
  estimate_g: number;
  consumed_g: number;
  segments?: UsageProjectionSegment[];
}

export interface UsageProjection {
  active: boolean;
  archive_id?: number;
  print_name?: string | null;
  layer_num?: number;
  total_layers?: number;
  total_layers_source?: 'mqtt' | 'file' | 'unknown';
  slots?: UsageProjectionSlot[];
}

const printerStatusReads = createPrinterStatusBatcher(
  (id, signal) => {
    return farmRead(`printer-status:${id}`, signal, owned => request<PrinterStatus>(`/printers/${id}/status`, { signal: owned }));
  },
  (ids, signal) => {
    return farmRead(`printer-status-batch:${ids.join(',')}`, signal, owned =>
      request<Record<string, PrinterStatus>>(`/printers/status/batch?${ids.map(id => `ids=${id}`).join('&')}`, { signal: owned }));
  },
  () => new ApiError('Printer not found', 404),
  () => authEpoch,
  // Grid-aligned card fallbacks fire a millisecond apart; one batch per tick.
  20,
);

// Only tracks outstanding reads; never stores a second status cache.
export const recordLivePrinterStatus = printerStatusReads.update;

// What every printer card reads by its own id: one request per tick for the page instead of
// one per card (`utils/idBatch.ts`). Each card keeps its own query and cache entry.
const idsQuery = (ids: number[]) => ids.map(id => `ids=${id}`).join('&');

/** The newest archive of a printer, as the card's "last print" line shows it. */
export interface LastPrint {
  id: number;
  print_name: string | null;
  filename: string;
  status: string;
  completed_at: string | null;
}

interface PrinterCardPlugs {
  main: SmartPlug | null;
  scripts: SmartPlug[];
}

/** A person's name and link for one external spool input (upstream #3874); either may be null. */
export interface ExternalInputSetting {
  name: string | null;
  link: string | null;
}

/**
 * A printer's named external inputs, keyed by the input's stored index (255, 0..8) –
 * `externalSlotIndex` of its tray (utils/trayIds), never the global tray id. Only inputs
 * that have a name or a link are listed.
 */
export type ExternalInputSettings = Record<number, ExternalInputSetting>;

const lastPrintReads = createIdBatcher<LastPrint | null>(
  ids => request<Record<string, LastPrint>>(`/archives/last-by-printer?${idsQuery(ids)}`),
  () => null,
);
const amsLabelReads = createIdBatcher<Record<number, string>>(
  ids => request<Record<string, Record<number, string>>>(`/printers/ams-labels/batch?${idsQuery(ids)}`),
  () => ({}),
);
const externalInputReads = createIdBatcher<ExternalInputSettings>(
  ids => request<Record<string, ExternalInputSettings>>(`/printers/external-inputs/batch?${idsQuery(ids)}`),
  () => ({}),
);
const cardPlugReads = createIdBatcher<PrinterCardPlugs>(
  ids => request<Record<string, PrinterCardPlugs>>(`/smart-plugs/by-printer/batch?${idsQuery(ids)}`),
  () => ({ main: null, scripts: [] }),
);
const haSensorReadingReads = createIdBatcher<PrinterHASensorReading[]>(
  ids => request<Record<string, PrinterHASensorReading[]>>(`/ha-sensors/readings/batch?${idsQuery(ids)}`),
  () => [],
);
const firmwareUpdateReads = createIdBatcher<FirmwareUpdateInfo>(
  ids => request<Record<string, FirmwareUpdateInfo>>(`/firmware/updates/batch?${idsQuery(ids)}`),
  () => new ApiError('Printer not found', 404),
);

/** Serialise inbox filters ONCE, for every route that takes them (list,
 *  read-all, clear). Only what is set travels: an empty value must not reach
 *  the server as a bare `?printer_id=`, and the three routes must agree or a
 *  bulk action would act on a different set than the one on screen. */
function inboxQuery(params: InboxFilters): URLSearchParams {
  const qs = new URLSearchParams();
  if (params.unread_only) qs.set('unread_only', 'true');
  if (params.severity) qs.set('severity', params.severity);
  if (params.printer_id) qs.set('printer_id', String(params.printer_id));
  if (params.event_type) qs.set('event_type', params.event_type);
  if (params.since) qs.set('since', params.since);
  return qs;
}

export interface FarmStartupState {
  state: 'starting' | 'held' | 'running' | 'stopping' | 'storage_unavailable' | 'readiness_failed' | 'restart_required';
  boot_id: string | null; hold_id: string | null; reason: string | null; since: string | null;
  ready: boolean; can_resume: boolean;
}

export interface NpOrigin {
  name: string;
  sender: string;
  contact: string;
  phone: string;
  city: string;
  address: string;
  kind: 'Warehouse' | 'Doors';
  payer: 'Sender' | 'Recipient';
  payment: 'Cash' | 'NonCash';
  declared_uah: number;
}
export interface NpEntry { ref: string; name: string; phone?: string | null; city?: string | null }
export interface NpKeyCheck {
  status: 'ok' | 'missing' | 'unreadable' | 'denied' | 'refused' | 'unavailable';
  senders: number | null;
  at_least: boolean;
}
export interface NpStatus { configured: boolean; origins: NpOrigin[] }
export type NpDirectory = 'senders' | 'contacts' | 'cities' | 'branches' | 'addresses';

export interface NpRoute {
  declared_uah?: number;
  origin: string;
  city: string;
  branch: string;
  units: number;
  packing: { groups: BoxGroup[] };
}
export interface NpEstimate {
  places: number;
  gross_g: number;
  volume_g: number;
  declared_uah: number;
  payer: 'Sender' | 'Recipient';
  cost_uah: string | null;
  issues: string[];
}

export interface NpBooking {
  issue_id: number;
  operation: string;
  waybill: string | null;
  places: number;
  needs_check: boolean;
  refused?: boolean;
  can_retry?: boolean;
}

export const api = {
  releaseNpBooking: (id: number, operation: string) =>
    request<void>(`/nova-poshta/issues/${id}/release`, { method: 'POST', body: JSON.stringify({ operation }) }),
  retryNpBooking: (id: number, operation: string) =>
    request<NpBooking>(`/nova-poshta/issues/${id}/retry`, { method: 'POST', body: JSON.stringify({ operation }) }),
  npBooking: (id: number) => request<NpBooking | null>(`/nova-poshta/issues/${id}`),
  npAttach: (id: number, operation: string, number: string) =>
    request<NpBooking>(`/nova-poshta/issues/${id}/attach`, { method: 'POST', body: JSON.stringify({ operation, number }) }),
  npQuote: (route: NpRoute) => request<NpEstimate>('/nova-poshta/quote', {
    method: 'POST', body: JSON.stringify(route),
  }),
  npOrigins: () => request<NpStatus>('/nova-poshta/origins'),
  setNpKey: (key: string) => request<{ configured: boolean }>('/nova-poshta/key', {
    method: 'PUT', body: JSON.stringify({ key }),
  }),
  checkNpKey: () => request<NpKeyCheck>('/nova-poshta/key/check', { method: 'POST' }),
  removeNpKey: () => request<{ configured: boolean }>('/nova-poshta/key', { method: 'DELETE' }),
  saveNpOrigins: (origins: NpOrigin[]) => request<NpStatus>('/nova-poshta/origins', {
    method: 'PUT', body: JSON.stringify({ origins }),
  }),
  npDirectory: (kind: NpDirectory, parent?: string, query?: string, page = 1) =>
    request<NpEntry[]>('/nova-poshta/directory', {
      method: 'POST', body: JSON.stringify({ kind, parent, query, page }),
    }),
  getFarmStartup: () => request<FarmStartupState>('/system/farm-startup'),
  resumeFarmStartup: (expected_boot_id: string, expected_hold_id: string) =>
    request<FarmStartupState>('/system/farm-startup/resume', {
      method: 'POST', body: JSON.stringify({ expected_boot_id, expected_hold_id }),
    }),
  getMonitorSnapshot: (view: MonitorView, signal?: AbortSignal) =>
    request<MonitorSnapshot>(`/monitor/snapshot?view=${view}`, { signal }),
  getMonitorForecast: (signal?: AbortSignal) => request<FarmForecast>('/queue/forecast', { signal }),
  // Authentication
  getAuthStatus: () => request<AuthStatus>('/auth/status'),
  getEncryptionStatus: () => request<EncryptionStatus>('/auth/encryption-status'),
  setupAuth: (data: SetupRequest) =>
    request<SetupResponse>('/auth/setup', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  login: (data: LoginRequest) =>
    request<LoginResponse>('/auth/login', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  logout: () =>
    request<{ message: string }>('/auth/logout', {
      method: 'POST',
    }),
  getCurrentUser: () => request<UserResponse>('/auth/me'),

  // Advanced Authentication
  testSMTP: (data: TestSMTPRequest) =>
    request<TestSMTPResponse>('/auth/smtp/test', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getSMTPSettings: () => request<SMTPSettings | null>('/auth/smtp'),
  saveSMTPSettings: (data: SMTPSettings) =>
    request<{ message: string }>('/auth/smtp', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  enableAdvancedAuth: () =>
    request<{ message: string; advanced_auth_enabled: boolean }>('/auth/advanced-auth/enable', {
      method: 'POST',
    }),
  disableAdvancedAuth: () =>
    request<{ message: string; advanced_auth_enabled: boolean }>('/auth/advanced-auth/disable', {
      method: 'POST',
    }),
  getAdvancedAuthStatus: () => request<AdvancedAuthStatus>('/auth/advanced-auth/status'),
  // LDAP Authentication
  getLDAPStatus: () => request<LDAPStatus>('/auth/ldap/status'),
  testLDAP: (data?: AppSettingsUpdate) =>
    request<LDAPTestResponse>('/auth/ldap/test', {
      method: 'POST',
      body: data ? JSON.stringify(data) : undefined,
    }),
  forgotPassword: (data: ForgotPasswordRequest) =>
    request<ForgotPasswordResponse>('/auth/forgot-password', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // H-6: confirm password reset using the token from the emailed link
  forgotPasswordConfirm: (token: string, newPassword: string) =>
    request<ForgotPasswordResponse>('/auth/forgot-password/confirm', {
      method: 'POST',
      body: JSON.stringify({ token, new_password: newPassword }),
    }),
  resetUserPassword: (data: ResetPasswordRequest) =>
    request<ResetPasswordResponse>('/auth/reset-password', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // 2FA (§18.1)
  get2FAStatus: () => request<TwoFAStatus>('/auth/2fa/status'),
  setupTOTP: () => request<TOTPSetupResponse>('/auth/2fa/totp/setup', { method: 'POST' }),
  enableTOTP: (code: string) =>
    request<TOTPEnableResponse>('/auth/2fa/totp/enable', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  disableTOTP: (code: string) =>
    request<{ message: string }>('/auth/2fa/totp/disable', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  regenerateBackupCodes: (code: string) =>
    request<BackupCodesResponse>('/auth/2fa/totp/regenerate-backup-codes', {
      method: 'POST',
      body: JSON.stringify({ code }),
    }),
  enableEmailOTP: () =>
    request<{ message: string; setup_token: string }>('/auth/2fa/email/enable', { method: 'POST' }),
  confirmEnableEmailOTP: (setup_token: string, code: string) =>
    request<{ message: string }>('/auth/2fa/email/enable/confirm', {
      method: 'POST',
      body: JSON.stringify({ setup_token, code }),
    }),
  disableEmailOTP: (password: string) =>
    request<{ message: string }>('/auth/2fa/email/disable', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  sendEmailOTP: (preAuthToken: string) =>
    request<{ message: string; pre_auth_token?: string }>('/auth/2fa/email/send', {
      method: 'POST',
      body: JSON.stringify({ pre_auth_token: preAuthToken }),
    }),
  verify2FA: (data: TwoFAVerifyRequest) =>
    request<LoginResponse>('/auth/2fa/verify', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // The endpoint re-authenticates: an admin with a local password MUST send it
  // (OIDC/LDAP-only admins are exempt). A bodyless call is a guaranteed 401.
  admin2FADisable: (userId: number, adminPassword?: string) =>
    request<{ message: string }>(`/auth/2fa/admin/${userId}`, {
      method: 'DELETE',
      body: JSON.stringify({ admin_password: adminPassword ?? null }),
    }),

  // OIDC (§18.2)
  getOIDCProviders: () => request<OIDCLoginProvider[]>('/auth/oidc/providers'),
  getOIDCProvidersAll: () => request<OIDCProvider[]>('/auth/oidc/providers/all'),
  createOIDCProvider: (data: OIDCProviderCreate) =>
    request<OIDCProvider>('/auth/oidc/providers', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateOIDCProvider: (id: number, data: Partial<OIDCProviderCreate>) =>
    request<OIDCProvider>(`/auth/oidc/providers/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteOIDCProvider: (id: number) =>
    request<{ message: string }>(`/auth/oidc/providers/${id}`, { method: 'DELETE' }),
  getOIDCAuthorizeUrl: (providerId: number, rememberMe = false) =>
    request<{ auth_url: string }>(`/auth/oidc/authorize/${providerId}?remember_me=${rememberMe}`),
  exchangeOIDCToken: (oidcToken: string) =>
    request<LoginResponse>('/auth/oidc/exchange', {
      method: 'POST',
      body: JSON.stringify({ oidc_token: oidcToken }),
    }),
  getOIDCLinks: () => request<OIDCLink[]>('/auth/oidc/links'),
  deleteOIDCLink: (providerId: number) =>
    request<{ message: string }>(`/auth/oidc/links/${providerId}`, { method: 'DELETE' }),

  // Users
  getUsers: () => request<UserResponse[]>('/users/'),
  // ⚠️ Cache this under its own react-query key ('users-slim'). The full
  // listing owns 'users', and the two shapes would clobber each other —
  // whichever resolved last would win, and a consumer reading `email` off a
  // slim row gets undefined rather than an error.
  getUsersSlim: () => request<UserSlim[]>('/users/slim'),
  getUser: (id: number) => request<UserResponse>(`/users/${id}`),
  createUser: (data: UserCreate) =>
    request<UserResponse>('/users/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateUser: (id: number, data: UserUpdate) =>
    request<UserResponse>(`/users/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteUser: (id: number, deleteItems: boolean = false) =>
    request<{ deleted: true; counts: { archives: number; library_files: number; queue_items: number; auto_queue_items: number }; affected_orders: { id: number; name: string; prints: number; jobs: number }[] } | void>(`/users/${id}?delete_items=${deleteItems}`, {
      method: 'DELETE',
    }),
  getUserItemsCount: (id: number) =>
    request<{ archives: number; queue_items: number; library_files: number; auto_queue_items: number }>(`/users/${id}/items-count`),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<{ message: string }>('/users/me/change-password', {
      method: 'POST',
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    }),

  // User Email Notifications
  getUserEmailPreferences: () =>
    request<UserEmailPreferences>('/user-notifications/preferences'),
  updateUserEmailPreferences: (data: UserEmailPreferences) =>
    request<UserEmailPreferences>('/user-notifications/preferences', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  // In-app inbox
  getInbox: (params: InboxFilters & { page?: number; per_page?: number } = {}) => {
    const qs = inboxQuery(params);
    if (params.page) qs.set('page', String(params.page));
    // -1 is the size selector's "All"; the endpoint spells that `all=true`.
    if (params.per_page === -1) qs.set('all', 'true');
    else if (params.per_page) qs.set('per_page', String(params.per_page));
    return request<InboxListResponse>(`/inbox/?${qs}`);
  },
  getInboxUnreadCount: () => request<InboxUnreadCount>('/inbox/unread-count'),
  markInboxRead: (id: number) => request<InboxItem>(`/inbox/${id}/read`, { method: 'POST' }),
  markInboxAllRead: (params: InboxFilters = {}) =>
    request<{ updated: number }>(`/inbox/read-all?${inboxQuery(params)}`, { method: 'POST' }),
  deleteInboxItem: (id: number) => request<void>(`/inbox/${id}`, { method: 'DELETE' }),
  clearInbox: (params: InboxFilters = {}) =>
    request<{ deleted: number }>(`/inbox/?${inboxQuery(params)}`, { method: 'DELETE' }),
  getInboxSubscriptions: () => request<InboxSubscriptions>('/inbox/subscriptions'),
  updateInboxSubscriptions: (events: string[] | null) =>
    request<InboxSubscriptions>('/inbox/subscriptions', { method: 'PUT', body: JSON.stringify({ events }) }),

  // Groups
  getPermissions: () => request<PermissionsListResponse>('/groups/permissions'),
  getGroups: () => request<Group[]>('/groups/'),
  getGroup: (id: number) => request<GroupDetail>(`/groups/${id}`),
  getPrinterAccess: (printerId: number) => request<PrinterAccess>(`/printers/${printerId}/access`),
  createGroup: (data: GroupCreate) =>
    request<Group>('/groups/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateGroup: (id: number, data: GroupUpdate) =>
    request<Group>(`/groups/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteGroup: (id: number) =>
    request<void>(`/groups/${id}`, {
      method: 'DELETE',
    }),
  addUserToGroup: (groupId: number, userId: number) =>
    request<void>(`/groups/${groupId}/users/${userId}`, {
      method: 'POST',
    }),
  removeUserFromGroup: (groupId: number, userId: number) =>
    request<void>(`/groups/${groupId}/users/${userId}`, {
      method: 'DELETE',
    }),

  // Printers
  getPrinters: () => request<Printer[]>('/printers/'),
  getUsbCameras: (signal?: AbortSignal) =>
    request<UsbCameraListing>('/printers/usb-cameras?include_configured=true', { signal }),
  getModelCompatibility: () => request<{ models: Record<string, string[]> }>('/printers/model-compatibility'),
  getUsageProjection: (id: number, signal?: AbortSignal) => request<UsageProjection>(`/printers/${id}/usage-projection`, { signal }),
  // Includes archived (soft-retired) printers — used by the Settings restore
  // section and the Archives history filter. A separate method (not a param on
  // getPrinters) so the many bare `queryFn: api.getPrinters` call sites keep
  // their Printer[] inference.
  getPrintersWithArchived: () => request<Printer[]>('/printers/?include_archived=true'),
  archivePrinter: (id: number) =>
    request<Printer & { cancelled_items: number }>(`/printers/${id}/archive`, { method: 'POST' }),
  unarchivePrinter: (id: number) =>
    request<Printer>(`/printers/${id}/unarchive`, { method: 'POST' }),
  getPrinter: (id: number) => request<Printer>(`/printers/${id}`),
  createPrinter: (data: PrinterCreate) =>
    request<Printer>('/printers/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updatePrinter: (id: number, data: Partial<PrinterCreate>) =>
    request<Printer>(`/printers/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  // Re-advertise every assigned, loaded, non-RFID slot under the printer's
  // backup-compatibility policy. A dry run answers the preview without
  // touching MQTT; a real apply is refused while a print runs.
  getWledPresets: (id: number, baseUrl: string) =>
    request<WLEDPreset[]>(`/printers/${id}/wled/presets`, {
      method: 'POST',
      body: JSON.stringify({ base_url: baseUrl }),
    }),
  testWledConnection: (id: number, baseUrl: string) =>
    request<WLEDConnectionInfo>(`/printers/${id}/wled/test-connection`, {
      method: 'POST',
      body: JSON.stringify({ base_url: baseUrl }),
    }),
  testWledPreset: (id: number, baseUrl: string, presetId: number) =>
    request<{ success: boolean }>(`/printers/${id}/wled/test-preset`, {
      method: 'POST',
      body: JSON.stringify({ base_url: baseUrl, preset_id: presetId }),
    }),
  applyAmsBackupCompatibility: (id: number, dryRun: boolean) =>
    request<BackupCompatibilityApplyResult>(`/printers/${id}/ams-policies/backup-compatibility/apply`, {
      method: 'POST',
      body: JSON.stringify({ dry_run: dryRun }),
    }),
  deletePrinter: (id: number, deleteArchives: boolean = true) =>
    request<{ status: string; archives_deleted: boolean }>(
      `/printers/${id}?delete_archives=${deleteArchives}`,
      { method: 'DELETE' }
    ),
  getPrinterLocations: () =>
    request<{ locations: PrinterLocationListItem[] }>('/printer-locations'),
  createPrinterLocation: (name: string, parentId: number | null = null) =>
    request<PrinterLocation>('/printer-locations', {
      method: 'POST',
      body: JSON.stringify({ name, parent_id: parentId }),
    }),
  // Partial on purpose: renaming must not move a location, and moving one back
  // to the top level has to be sayable as an explicit null.
  updatePrinterLocation: (id: number, payload: { name?: string; parent_id?: number | null }) =>
    request<PrinterLocation>(`/printer-locations/${id}`, { method: 'PATCH', body: JSON.stringify(payload) }),
  deletePrinterLocation: (id: number) =>
    request<{ deleted: number }>(`/printer-locations/${id}`, { method: 'DELETE' }),
  getPrinterTags: () => request<{ tags: PrinterTagListItem[] }>('/printer-tags'),
  /** A location and / or tags for several printers at once; the server applies all or none. */
  placePrinters: (body: {
    printer_ids: number[];
    set_location: boolean;
    location_id: number | null;
    add_tag_ids: number[];
    remove_tag_ids: number[];
  }) => request<{ updated: number }>('/printers/placement', { method: 'POST', body: JSON.stringify(body) }),
  createPrinterTag: (name: string, color: string | null = null) =>
    request<PrinterTag>('/printer-tags', { method: 'POST', body: JSON.stringify({ name, color }) }),
  /**
   * `color` absent keeps the current one; `color: null` clears it.
   *
   * ⚠️ `name` is required by the backend schema (the patch model inherits the
   * create one), so a colour change sends the name the tag already has.
   */
  updatePrinterTag: (id: number, patch: { name?: string; color?: string | null }) =>
    request<PrinterTag>(`/printer-tags/${id}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  deletePrinterTag: (id: number) => request<{ deleted: number }>(`/printer-tags/${id}`, { method: 'DELETE' }),
  getPrinterDepreciation: (printerId: number) =>
    request<PrinterDepreciation>(`/printers/${printerId}/depreciation`),
  commissionPrinter: (printerId: number, body: PrinterCommission) =>
    request<PrinterDepreciation>(`/printers/${printerId}/depreciation/commission`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  revaluePrinter: (printerId: number, body: PrinterRevaluation) =>
    request<PrinterDepreciation>(`/printers/${printerId}/depreciation/revaluations`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deletePrinterValuation: (printerId: number, valuationId: number) =>
    request<PrinterDepreciation>(`/printers/${printerId}/depreciation/valuations/${valuationId}`, {
      method: 'DELETE',
    }),
  getDeveloperModeWarnings: () =>
    request<{ printer_id: number; name: string }[]>('/printers/developer-mode-warnings'),
  getFilamentStock: () => request<FilamentStock>('/inventory/filament-stock'),
  getAvailableFilaments: (model: string, locationId?: number) => {
    const params = new URLSearchParams({ model });
    if (locationId) params.set('location_id', String(locationId));
    return request<Array<{ type: string; color: string; tray_info_idx: string; tray_sub_brands: string; extruder_id: number | null }>>(`/printers/available-filaments?${params}`);
  },
  getPrinterStatus: printerStatusReads.get,
  refreshPrinterStatus: (id: number) =>
    request<{ status: string }>(`/printers/${id}/refresh-status`, {
      method: 'POST',
    }),
  connectPrinter: (id: number) =>
    request<{ connected: boolean }>(`/printers/${id}/connect`, {
      method: 'POST',
    }),
  disconnectPrinter: (id: number) =>
    request<{ connected: boolean }>(`/printers/${id}/disconnect`, {
      method: 'POST',
    }),
  testExternalCamera: (printerId: number, url: string | undefined, cameraType: string, source: 'stream' | 'snapshot' = 'stream') =>
    request<{ success: boolean; error?: string; resolution?: string }>(
      `/printers/${printerId}/camera/external/test`,
      { method: 'POST', body: JSON.stringify({ ...(url ? { url } : {}), camera_type: cameraType, source }) }
    ),

  // Print Control
  stopPrint: (printerId: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/print/stop`, {
      method: 'POST',
    }),
  pausePrint: (printerId: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/print/pause`, {
      method: 'POST',
    }),
  resumePrint: (printerId: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/print/resume`, {
      method: 'POST',
    }),
  // The plate changer was refilled and its bin emptied: its count starts full again (upstream #3575).
  refillPlates: (printerId: number) =>
    request<Printer>(`/printers/${printerId}/refill-plates`, { method: 'POST' }),
  // Both answers to a full plate may carry the print's defects (spec 2026-09-11 §5);
  // without a body they behave exactly as before.
  clearPlate: (printerId: number, body?: PlateAnswerBody) =>
    request<{ success: boolean; message: string } & ShelfByHand>(
      `/printers/${printerId}/clear-plate`,
      {
        method: 'POST',
        ...(body ? { body: JSON.stringify(body) } : {}),
      },
    ),
  // The other answer to a full plate: re-arm the job that just finished and
  // print it again. Same permission as clearPlate — two answers, one question.
  repeatPrint: (printerId: number, body?: PlateAnswerBody) =>
    request<{ success: boolean; item_id: number } & ShelfByHand>(
      `/printers/${printerId}/repeat-print`,
      {
        method: 'POST',
        ...(body ? { body: JSON.stringify(body) } : {}),
      },
    ),
  getWaitingPrint: (printerId: number) => request<WaitingPrint>(`/printers/${printerId}/waiting-print`),
  startCalibration: (printerId: number, options: {
    bed_leveling?: boolean;
    vibration?: boolean;
    motor_noise?: boolean;
    nozzle_offset?: boolean;
    high_temp_heatbed?: boolean;
    lidar?: boolean;
    clump_pos?: boolean;
  }) => {
    const params = new URLSearchParams();
    Object.entries(options).forEach(([k, v]) => { if (v) params.set(k, 'true'); });
    return request<{ success: boolean }>(`/printers/${printerId}/calibration?${params}`, { method: 'POST' });
  },

  // Which device calibrations this printer's model+firmware supports (hybrid:
  // mirrored BS config base + live support_* MQTT flags) — drives the dialog.
  getCalibrationOptions: (printerId: number) =>
    request<{
      lidar: boolean;
      bed_leveling: boolean;
      vibration: boolean;
      motor_noise: boolean;
      nozzle_offset: boolean;
      high_temp_heatbed: boolean;
      clump_pos: boolean;
    }>(`/printers/${printerId}/calibration/options`),

  // Get current print user (for reprint tracking - Issue #206). `{}` when no run is bound to the
  // printer: the user of an earlier run is never reported for the print on the plate now.
  getCurrentPrintUser: (printerId: number) =>
    request<{ user_id?: number; username?: string }>(`/printers/${printerId}/current-print-user`),

  // Print Speed Control
  setPrintSpeed: (printerId: number, mode: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/print-speed?mode=${mode}`, {
      method: 'POST',
    }),

  // The card's Z arrows use jogAxis('z', …) — BambuStudio's arrow convention,
  // like the motion window. POST /printers/{id}/bed-jog stays for API clients:
  // it takes a model-independent nozzle-bed GAP, which on an i3 bed-slinger is
  // the opposite sign of an arrow (upstream #1334, audit D11).
  homeAxes: (printerId: number, axes: 'z' | 'xy' | 'all' = 'z') =>
    request<{ success: boolean; message: string }>(
      `/printers/${printerId}/home-axes?axes=${axes}`,
      { method: 'POST' },
    ),

  // Chamber Light Control
  setChamberLight: (printerId: number, on: boolean) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/chamber-light?on=${on}`, {
      method: 'POST',
    }),

  // The BIQU Panda Breath bound to this printer (upstream #1466): one change per call.
  sendPandaBreathCommand: (printerId: number, command: PandaBreathCommand) =>
    request<{ success: boolean }>(`/printers/${printerId}/panda-breath`, {
      method: 'POST',
      body: JSON.stringify(command),
    }),

  // Airduct fan speed. Addressed by the part id the status reports, because the
  // same id is a different fan on different models (part 10 is the left aux on
  // a P2S and the right one on an X2D).
  // `confirm` acknowledges the mid-print warning — BambuStudio's "Change
  // Anyway". The server refuses without it while a print is running, so the
  // guard survives a client that never shows the dialog.
  setFanSpeed: (printerId: number, partId: number, percent: number, confirm = false) =>
    request<{ success: boolean; part_id: number; percent: number }>(
      `/printers/${printerId}/fan-speed?part_id=${partId}&percent=${percent}&confirm=${confirm}`,
      { method: 'POST' },
    ),

  // One heater's target temperature. `target` of 0 turns it off — that is the
  // only value exempt from the range, and BambuStudio treats it the same way
  // (`TempInput::AddTemp(0)`).
  //
  // Bounds come from `status.temperature_limits` rather than from constants
  // here: they depend on the model, on what the printer reported, and on the
  // mains voltage, so a copy in the browser would disagree the first time any
  // of those changed. `extruder_index` is ignored for bed and chamber.
  //
  // ⚠️ There is deliberately no `confirm` — unlike the fans, adjusting a
  // temperature mid-print is ordinary tuning and BambuStudio gates none of the
  // three on print state.
  setTemperature: (
    printerId: number,
    part: 'nozzle' | 'bed' | 'chamber',
    target: number,
    extruderIndex = 0,
    // H3C: the operator confirmed Studio's "switches to heating" question (409 chamber_switches_to_heating).
    confirmHeatingSwitch = false,
  ) =>
    request<{ success: boolean; part: string; target: number; limits: number[] }>(
      `/printers/${printerId}/temperature?part=${part}&target=${target}&extruder_index=${extruderIndex}` +
        (confirmHeatingSwitch ? '&confirm_heating_switch=true' : ''),
      { method: 'POST' },
    ),

  // Every HMS description BamDude knows for one printer model.
  //
  // ⚠️ Served, not bundled. The catalogue is ~4 MB of English across seven
  // models and used to be a 118 KB constant inside a React component. It also
  // changes when Bambu ships a firmware, not when we deploy.
  //
  // ⚠️ `device` is the serial number's first three characters — the same key
  // the backend uses for HMS actions. An unknown one answers an empty map
  // rather than another model's text: the same code describes different
  // mechanisms on different machines.
  getHMSDescriptions: (device: string, lang: string) =>
    request<{ device: string; lang: string; descriptions: Record<string, string> }>(
      `/hms/descriptions?device=${encodeURIComponent(device)}&lang=${encodeURIComponent(lang)}`,
    ),

  // Ask the printer whether there is room for this print's timelapse.
  // ⚠️ The answer does NOT come back here — the printer republishes its free
  // space in the next status push, so callers re-read the status after asking.
  checkTimelapseStorage: (printerId: number, totalLayer: number, storage?: string | null) =>
    request<{ success: boolean; storage: string; storage_low: boolean; free_kb: number | null }>(
      `/printers/${printerId}/timelapse/check-storage?total_layer=${totalLayer}` +
        (storage ? `&storage=${storage}` : ''),
      { method: 'POST' },
    ),

  // Delete the oldest recording to make room. ⚠️ Destructive, and the printer
  // chooses which file goes. Offered only where it has internal storage.
  // ⚠️ Pass the medium the operator picked. Without it the server falls back to
  // the computed default, which on a machine with internal storage is always
  // "internal" — so freeing space for a card-bound recording would delete an
  // eMMC video and leave the card as full as it was.
  deleteOldestTimelapse: (printerId: number, totalLayer: number, storage?: string | null) =>
    request<{ success: boolean; storage: string }>(
      `/printers/${printerId}/timelapse/delete-oldest?total_layer=${totalLayer}` +
        (storage ? `&storage=${storage}` : ''),
      { method: 'POST' },
    ),

  // Move one axis by hand. `distance` is signed millimetres; on Z and E
  // negative is the UI's "up" (closing the nozzle-bed gap / retracting).
  //
  // ⚠️ The backend picks the wire protocol per printer, and on machines that
  // speak the newer one the distance collapses to a direction plus a
  // coarse/fine flag (BambuStudio's `xyz_ctrl` carries nothing else). So do NOT
  // present this as a precise measurement — offer the same fixed 1 mm / 10 mm
  // steps BambuStudio does.
  jogAxis: (printerId: number, axis: 'x' | 'y' | 'z' | 'e', distance: number, extruderIndex = 0) =>
    request<{ success: boolean; axis: string; distance: number }>(
      `/printers/${printerId}/jog?axis=${axis}&distance=${distance}&extruder_index=${extruderIndex}`,
      { method: 'POST' },
    ),

  // Release the stepper motors (M84) so the toolhead can be pushed by hand.
  // ⚠️ This drops whatever Z was holding — the bed on most machines, the
  // toolhead on a bed-slinger.
  disableSteppers: (printerId: number) =>
    request<{ success: boolean }>(`/printers/${printerId}/disable-steppers`, { method: 'POST' }),

  // Air-duct mode, and its "Filter" sub-mode. `confirm` acknowledges the
  // mid-print filtration warning — it does NOT lift the mode-change refusal,
  // which is absolute while a print runs (BambuStudio refuses it outright).
  setAirductMode: (printerId: number, modeId: number, submode = -1, confirm = false) =>
    request<{ success: boolean; mode_id: number; submode: number }>(
      `/printers/${printerId}/airduct-mode?mode_id=${modeId}&submode=${submode}&confirm=${confirm}`,
      { method: 'POST' },
    ),

  // AMS Drying Control
  startDrying: (printerId: number, amsId: number, temp: number, duration: number, filament: string = '', rotateTray: boolean = false) =>
    request<{ status: string; ams_id: number; temp: number; duration: number }>(
      `/printers/${printerId}/drying/start?ams_id=${amsId}&temp=${temp}&duration=${duration}&filament=${encodeURIComponent(filament)}&rotate_tray=${rotateTray}`,
      { method: 'POST' }
    ),
  stopDrying: (printerId: number, amsId: number) =>
    request<{ status: string; ams_id: number }>(
      `/printers/${printerId}/drying/stop?ams_id=${amsId}`,
      { method: 'POST' }
    ),
  getDryingPlan: (printerId: number, amsId: number) =>
    request<DryingPlan>(`/printers/${printerId}/ams/${amsId}/drying-plan`),
  listScheduledDryings: (printerId?: number) =>
    request<ScheduledDryingRun[]>(`/scheduled-dryings${printerId !== undefined ? `?printer_id=${printerId}` : ''}`),
  createScheduledDrying: (body: ScheduledDryingInput) =>
    request<ScheduledDryingRun>('/scheduled-dryings', { method: 'POST', body: JSON.stringify(body) }),
  cancelScheduledDrying: (id: number) =>
    request<{ status: string; id: number }>(`/scheduled-dryings/${id}`, { method: 'DELETE' }),
  listDryingSchedules: (printerId?: number) =>
    request<DryingScheduleList>(`/drying-schedules${printerId !== undefined ? `?printer_id=${printerId}` : ''}`),
  createDryingSchedule: (body: DryingScheduleInput) =>
    request<DryingSchedule>('/drying-schedules', { method: 'POST', body: JSON.stringify(body) }),
  updateDryingSchedule: (id: number, body: Partial<DryingScheduleInput>) =>
    request<DryingSchedule>(`/drying-schedules/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteDryingSchedule: (id: number) =>
    request<{ status: string; id: number }>(`/drying-schedules/${id}`, { method: 'DELETE' }),

  // Skip Objects
  getPrintableObjects: (printerId: number, signal?: AbortSignal) =>
    request<{
      objects: Array<{ id: number; name: string; x: number | null; y: number | null; norm?: boolean; skipped: boolean; marker: { x: number; y: number } }>;
      total: number;
      skipped_count: number;
      is_printing: boolean;
      bbox_all: [number, number, number, number] | null;
      // True when not one object could be located in the plate's colour map, so
      // every marker came from the grid fallback rather than the real layout.
      positions_approximate?: boolean;
    }>(`/printers/${printerId}/print/objects`, { signal }),

  /** Start or stop recording this printer's MQTT traffic to a file.
   *
   * Nothing caps the file — recording runs until it is switched off. A 409
   * means the printer has no live connection to tee; that is surfaced rather
   * than swallowed, because a silent failure would leave the operator
   * believing a recording is running.
   */
  setMQTTRecording: (printerId: number, enabled: boolean) =>
    request<{ enabled: boolean; file: string }>(`/printers/${printerId}/mqtt-recording`, {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  skipObjects: (printerId: number, objectIds: number[]) =>
    request<{ success: boolean; message: string; skipped_objects: number[] }>(
      `/printers/${printerId}/print/skip-objects`,
      {
        method: 'POST',
        body: JSON.stringify(objectIds),
      }
    ),

  // HMS Errors
  clearHMSErrors: (printerId: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/hms/clear`, { method: 'POST' }),

  // Hide / un-hide one hms[] stack entry on one printer, by its full 16-char
  // code, until the printer itself drops it. Clear cannot touch the stack.
  muteHMSError: (printerId: number, fullCode: string) =>
    request<{ success: boolean }>(`/printers/${printerId}/hms/mute`, {
      method: 'POST',
      body: JSON.stringify({ full_code: fullCode }),
    }),
  unmuteHMSError: (printerId: number, fullCode: string) =>
    request<{ success: boolean }>(`/printers/${printerId}/hms/unmute`, {
      method: 'POST',
      body: JSON.stringify({ full_code: fullCode }),
    }),

  executeHMSAction: (printerId: number, data: HMSActionBody) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/hms/execute-action`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // AMS Control
  refreshAmsSlot: (printerId: number, amsId: number, slotId: number) =>
    request<{ success: boolean; message: string }>(
      `/printers/${printerId}/ams/${amsId}/slot/${slotId}/refresh`,
      { method: 'POST' }
    ),

  // AMS load/unload (#891) — granular ams_change_filament primitives.
  // tray_id semantics: 0..15 = AMS slot, 254 = external spool / Ext-L, 255 = Ext-R (H2D).
  // extruderId (0 = right, 1 = left) names the hotend to feed — only on a
  // printer with a Filament Track Switch, where the backend requires it for an
  // AMS slot and refuses it everywhere else, as BambuStudio sends it (9500c046).
  // confirmHotChamber — a direct rack: load although the chamber is near the filament's softening
  // temperature (Studio's "Continue loading" after 409 chamber_too_hot_for_load).
  amsLoadFilament: (printerId: number, trayId: number, extruderId?: number, confirmHotChamber = false) =>
    request<{ success: boolean; tray_id: number }>(
      `/printers/${printerId}/ams/load?tray_id=${trayId}` +
        (extruderId !== undefined ? `&extruder_id=${extruderId}` : '') +
        (confirmHotChamber ? '&confirm_hot_chamber=true' : ''),
      { method: 'POST' }
    ),
  // P3C "Read all": every AMS 3P slot's tag.
  readAllAmsRfid: (printerId: number, amsId: number) =>
    request<{ success: boolean }>(`/printers/${printerId}/ams/${amsId}/read-all`, { method: 'POST' }),
  // A direct rack's running filament change: Retry (only after an error) or Stop.
  controlFilamentChange: (printerId: number, action: 'retry' | 'stop') =>
    request<{ success: boolean }>(`/printers/${printerId}/ams/filament-change/${action}`, { method: 'POST' }),
  // trayId names the slot to unload — what tells a dual-nozzle printer which
  // hotend to act on. Omitted: whatever the printer-wide tray_now names.
  amsUnloadAll: (printerId: number) =>
    request<{ success: boolean; trays: number[] }>(`/printers/${printerId}/ams/unload-all`, { method: 'POST' }),
  amsUnloadFilament: (printerId: number, trayId?: number) =>
    request<{ success: boolean }>(
      `/printers/${printerId}/ams/unload` + (trayId !== undefined ? `?tray_id=${trayId}` : ''),
      { method: 'POST' }
    ),

  // AMS Settings dialog (BS port). Mirrors backend/app/schemas/ams_settings.py
  // — keep field names in sync.
  getAmsSettings: (printerId: number) =>
    request<AmsSettingsGetResponse>(`/printers/${printerId}/ams/settings`),
  postAmsSettings: (printerId: number, body: AmsSettingsPostBody) =>
    request<AmsSettingsPostResponse>(`/printers/${printerId}/ams/settings`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  getPrinterSettings: (printerId: number) =>
    request<PrinterSettingsGetResponse>(`/printers/${printerId}/settings`),
  postPrinterSettings: (printerId: number, body: PrinterSettingsPostBody) =>
    request<PrinterSettingsPostResponse>(`/printers/${printerId}/settings`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Filament Calibration (m062 / Plan 2)
  getCalibrationCapabilities: (printerId: number) =>
    request<CalibCapabilities>(`/printers/${printerId}/calibration/capabilities`),
  startCalibrationSession: (printerId: number, body: StartSessionIn) =>
    request<CalibrationSessionOut>(`/printers/${printerId}/calibration/sessions`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getCalibrationSession: (sessionId: number) =>
    request<CalibrationSessionOut>(`/calibration/sessions/${sessionId}`),
  cancelCalibrationSession: (sessionId: number) =>
    request<void>(`/calibration/sessions/${sessionId}/cancel`, { method: 'POST' }),
  submitManualResult: (sessionId: number, body: ManualResultIn) =>
    request<ManualResultOut>(`/calibration/sessions/${sessionId}/manual-result`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  listAwaitingSessions: (printerId: number) =>
    request<CalibrationSessionOut[]>(
      `/calibration/sessions?printer_id=${printerId}&status=awaiting_user_input`,
    ),
  // All sessions for a printer that are still "live" (running or
  // awaiting user input). Used by the wizard's resume-banner to
  // surface an in-progress calibration after a page reload — the
  // operator sees "Resume / Discard" and the modal jumps straight
  // to the right step.
  listActiveSessions: (printerId: number) =>
    request<CalibrationSessionOut[]>(
      `/calibration/sessions?printer_id=${printerId}`,
    ),
  submitAutoResult: (sessionId: number, body: AutoResultIn) =>
    request<FilamentCalibrationOut[]>(`/calibration/sessions/${sessionId}/auto-result`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getCalibrationAutoResults: (printerId: number) =>
    request<ExtrusionCaliResultOut[]>(`/printers/${printerId}/calibration/auto-results`),
  listFilamentCalibrations: (params: {
    printer_id?: number;
    filament_id?: string;
    nozzle_diameter?: number;
    is_active?: boolean;
  }) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params)) {
      if (v != null) q.append(k, String(v));
    }
    return request<FilamentCalibrationOut[]>(`/filament-calibrations?${q.toString()}`);
  },
  setActiveCalibration: (caliId: number) =>
    request<FilamentCalibrationOut>(`/filament-calibrations/${caliId}/set-active`, {
      method: 'POST',
    }),
  deleteCalibration: (caliId: number) =>
    request<void>(`/filament-calibrations/${caliId}`, { method: 'DELETE' }),
  getPrinterCalibrationHistory: (printerId: number) =>
    request<PACalibHistoryEntryOut[]>(`/printers/${printerId}/calibration/history`),
  refreshPrinterCalibrationHistory: (
    printerId: number,
    nozzle_diameter: number,
    extruder_id: number = 0,
  ) =>
    request<{ sequence_id: string }>(
      `/printers/${printerId}/calibration/history/refresh?nozzle_diameter=${nozzle_diameter}&extruder_id=${extruder_id}`,
      { method: 'POST' },
    ),

  // MQTT recording. One mechanism: the recorder writes a file and this reads it
  // back. The in-memory buffer this replaced held a hundred messages and saw
  // only the commands that went through send_command.
  getMQTTRecording: (printerId: number, limit = 500) =>
    request<MQTTRecordingResponse>(`/printers/${printerId}/mqtt-recording?limit=${limit}`),
  clearMQTTRecording: (printerId: number) =>
    request<{ removed: number }>(`/printers/${printerId}/mqtt-recording`, {
      method: 'DELETE',
    }),
  downloadMQTTRecording: async (printerId: number) => {
    const blob = await fetchAuthorizedBlob(`${API_BASE}/printers/${printerId}/mqtt-recording/download`);
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `mqtt-printer-${printerId}.log`;
    document.body.appendChild(a);
    try {
      a.click();
    } finally {
      a.remove();
      window.URL.revokeObjectURL(url);
    }
  },

  // Printer File Manager
  // ``storage`` is optional everywhere: omitted, the backend answers with the
  // printer's default medium (internal when no card is inserted).
  getPrinterFiles: (
    printerId: number,
    path = '/',
    storage?: PrinterStorage,
    fileType?: PrinterFileType,
  ) =>
    request<{
      path: string;
      storage: PrinterStorage;
      type: PrinterFileType;
      // What the listing proves (G10 A). Absent from an older server, where every
      // answer reads as complete.
      status?: PrinterListingStatus;
      // ``files`` is the last complete listing, shown while the current one is not.
      stale?: boolean;
      reason?: string | null;
      files: Array<{
        name: string;
        is_directory: boolean;
        size: number;
        path: string;
        mtime?: string;
        mtime_quality?: string;
      }>;
    }>(
      `/printers/${printerId}/files?path=${encodeURIComponent(path)}${storageParam(storage)}` +
        (fileType ? `&type=${encodeURIComponent(fileType)}` : ''),
    ),
  getPrinterFileDownloadUrl: (printerId: number, path: string, storage?: PrinterStorage) =>
    `${API_BASE}/printers/${printerId}/files/download?path=${encodeURIComponent(path)}${storageParam(storage)}`,
  getPrinterFileGcodeUrl: (printerId: number, path: string, storage?: PrinterStorage) =>
    `${API_BASE}/printers/${printerId}/files/gcode?path=${encodeURIComponent(path)}${storageParam(storage)}`,
  getPrinterFilePlates: (printerId: number, path: string, storage?: PrinterStorage) =>
    request<{
      printer_id: number;
      path: string;
      filename: string;
      // The archive the file on the printer was recognised as, when one exists.
      // Its plate thumbnails are what `thumbnail_url` points at on that path;
      // null means the 3MF was read from the printer instead.
      archive_id: number | null;
      plates: Array<{
        index: number;
        name: string | null;
        objects: string[];
        has_thumbnail: boolean;
        thumbnail_url: string | null;
        print_time_seconds: number | null;
        filament_used_grams: number | null;
        filaments: Array<{
          slot_id: number;
          type: string;
          color: string;
          used_grams: number;
          used_meters: number;
        }>;
        mixed_filaments?: MixedFilament[];
      }>;
      is_multi_plate: boolean;
      // The bed the file was prepared for (upstream #3813); null when it does not say.
      build_volume?: { x: number; y: number; z: number } | null;
    }>(`/printers/${printerId}/files/plates?path=${encodeURIComponent(path)}${storageParam(storage)}`),
  // No per-plate image URL here on purpose: an <img> cannot carry the
  // Authorization header, so `getPrinterFilePlates` answers each plate's
  // `thumbnail_url` itself — an anonymous archive route or a data URL.
  // Downloads are jobs (G10 D): created once, prepared on the server's disk, polled,
  // and saved by the browser from a one-time URL. Nothing passes through a Blob.
  createPrinterDownloadJob: (
    printerId: number,
    body: { paths: string[]; storage?: PrinterStorage; sizes?: Record<string, number>; as_zip?: boolean; filename?: string },
  ) => request<DownloadJob>(`/printers/${printerId}/files/download-jobs`, { method: 'POST', body: JSON.stringify(body) }),
  listPrinterDownloadJobs: (printerId: number) =>
    request<{ jobs: DownloadJob[] }>(`/printers/${printerId}/files/download-jobs`),
  getPrinterDownloadJob: (printerId: number, jobId: string) =>
    request<DownloadJob>(`/printers/${printerId}/files/download-jobs/${jobId}`),
  cancelPrinterDownloadJob: (printerId: number, jobId: string) =>
    request<DownloadJob>(`/printers/${printerId}/files/download-jobs/${jobId}`, { method: 'DELETE' }),
  mintPrinterDownloadUrl: (printerId: number, jobId: string, acceptPartial = false) =>
    request<DownloadUrl>(`/printers/${printerId}/files/download-jobs/${jobId}/download-token`, {
      method: 'POST',
      body: JSON.stringify({ accept_partial: acceptPartial }),
    }),
  deletePrinterFile: (printerId: number, path: string, storage?: PrinterStorage) =>
    request<{ status: string; path: string }>(
      `/printers/${printerId}/files?path=${encodeURIComponent(path)}${storageParam(storage)}`,
      { method: 'DELETE' },
    ),
  clearPrinterSdCard: (printerId: number) =>
    request<{ status: string; deleted: number; failed: number; folders_removed: number; stopped?: boolean }>(
      `/printers/${printerId}/files/clear-sdcard`,
      { method: 'POST' },
    ),
  importPrinterFilesToLibrary: (
    printerId: number,
    paths: string[],
    folderId: number | null,
    storage?: PrinterStorage,
  ) =>
    request<{
      imported: Array<{
        path: string;
        library_file_id: number;
        filename: string;
        was_existing: boolean;
      }>;
      skipped: Array<{ path: string; reason: string; detail?: string }>;
    }>(`/printers/${printerId}/files/import-to-library`, {
      method: 'POST',
      body: JSON.stringify({ paths, folder_id: folderId, storage }),
    }),
  getPrinterStorage: (printerId: number) =>
    request<{ used_bytes: number | null; free_bytes: number | null }>(`/printers/${printerId}/storage`),

  // Archives
  getArchives: (params: ArchiveListParams = {}) => {
    const qs = archiveFilterSearchParams(params);
    if (params.all) qs.set('all', 'true');
    if (params.page && !params.all) qs.set('page', String(params.page));
    if (params.per_page && !params.all) qs.set('per_page', String(params.per_page));
    return request<PaginatedArchiveResponse>(`/archives/?${qs}`);
  },
  getArchiveFilterOptions: () => request<ArchiveFilterOptions>('/archives/filter-options'),
  getArchiveCleanupStatus: () => request<{
    enabled: boolean;
    days: number;
    last_run: {
      started_at: string;
      finished_at: string | null;
      groups_scanned: number;
      groups_skipped_active_print: number;
      groups_skipped_queue: number;
      groups_skipped_library: number;
      groups_cleared: number;
      archives_cleared: number;
      bytes_freed: number;
      errors: string[];
    } | null;
    next_run_at: string | null;
  }>('/archives/cleanup/status'),
  getArchiveCleanupPreview: (overrideDays?: number) => request<{
    enabled: boolean;
    days: number;
    cutoff?: string;
    groups: number;
    archives: number;
    bytes: number;
  }>(overrideDays ? `/archives/cleanup/preview?days=${overrideDays}` : '/archives/cleanup/preview'),
  runArchiveCleanup: (overrideDays?: number) => request<{
    started_at: string;
    finished_at: string | null;
    groups_scanned: number;
    groups_skipped_active_print: number;
    groups_skipped_queue: number;
    groups_skipped_library: number;
    groups_cleared: number;
    archives_cleared: number;
    bytes_freed: number;
    errors: string[];
  }>(overrideDays ? `/archives/cleanup/run?days=${overrideDays}` : '/archives/cleanup/run', { method: 'POST' }),
  getArchiveAggregate: (dateFrom?: string, dateTo?: string) => {
    const params = new URLSearchParams();
    if (dateFrom) params.set('date_from', dateFrom);
    if (dateTo) params.set('date_to', dateTo);
    const qs = params.toString();
    return request<ArchiveAggregate>(`/statistics/aggregate${qs ? `?${qs}` : ''}`);
  },
  getArchive: (id: number) => request<Archive>(`/archives/${id}`),
  // A source's swap declaration (swap-source-declaration spec r3 §4-§7): inspect copies the bytes, declare names
  // the very bytes inspected, and the refresh applies it to jobs the operator selected.
  inspectSwapDeclaration: (kind: SwapSourceKind, id: number) =>
    request<SwapDeclarationInspect>(`${swapSourcePath(kind, id)}/swap-declaration/inspect`, { method: 'POST' }),
  declareSwapSource: (
    kind: SwapSourceKind,
    id: number,
    body: { value: boolean; expected_sha256: string; expected_revision: string; operation_id: string },
  ) =>
    request<SwapDeclarationResult>(`${swapSourcePath(kind, id)}/swap-declaration`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  getSwapDeclarationHistory: (kind: SwapSourceKind, id: number) =>
    request<SwapDeclarationHistoryEntry[]>(`${swapSourcePath(kind, id)}/swap-declaration/history`),
  getSwapDeclarationJobs: (kind: SwapSourceKind, id: number) =>
    request<SwapRefreshListing>(`${swapSourcePath(kind, id)}/swap-declaration/jobs`),
  refreshSwapDeclarationJobs: (
    kind: SwapSourceKind,
    id: number,
    body: {
      declaration_id: string;
      source_revision: string;
      operation_id: string;
      jobs: { kind: SwapRefreshJobKind; id: number; revision: string }[];
    },
  ) =>
    request<SwapRefreshResult>(`${swapSourcePath(kind, id)}/swap-declaration/jobs/refresh`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  /**
   * Count one old order-less print into its product's free stock (pass 8).
   *
   * New prints are credited automatically; history deliberately is not, because
   * nobody knows which of last year's order-less prints were shipped. This is
   * the operator vouching for one of them. 409 for a print filed under an order
   * or one already standing on the shelf; an EMPTY list is a legitimate answer
   * (the plate may belong to no product).
   */
  countArchiveIntoStock: (id: number) =>
    request<StockMoved[]>(`/archives/${id}/count-into-stock`, { method: 'POST' }),
  getNo3MFWarning: () => request<No3MFWarning>('/archives/no-3mf-warning'),
  searchArchives: (query: string, options?: {
    printerId?: number;
    projectId?: number;
    status?: string;
    limit?: number;
    offset?: number;
  }) => {
    const params = new URLSearchParams();
    params.set('q', query);
    if (options?.printerId) params.set('printer_id', String(options.printerId));
    if (options?.projectId) params.set('project_id', String(options.projectId));
    if (options?.status) params.set('status', options.status);
    if (options?.limit) params.set('limit', String(options.limit));
    if (options?.offset) params.set('offset', String(options.offset));
    return request<Archive[]>(`/archives/search?${params}`);
  },
  rebuildSearchIndex: () => request<{ message: string }>('/archives/search/rebuild-index', { method: 'POST' }),
  updateArchive: (id: number, data: {
    // No `printer_id`: the printer is a fact of the run, and the server refuses a change (422).
    project_id?: number | null;
    // Pass 2. ⚠️ The server rejects (400) a line that belongs to a different
    // order than the one being set, and moving `project_id` without naming a
    // line silently clears a now-stale one.
    project_line_id?: number | null;
    print_name?: string;
    is_favorite?: boolean;
    tags?: string;
    notes?: string;
    cost?: number;
    failure_reason?: string | null;
    error_message?: string | null;
    // Terminal statuses only (`HAND_SET_ARCHIVE_STATUSES`); a running print's status is not
    // edited by hand at all (409).
    status?: string;
    quantity?: number;
    defective_count?: number;
    external_url?: string | null;
    parts_defective?: { id: number; defective: number }[];
    // Typed by hand (audit D6 part 2): the archive's figure only — statistics,
    // cost and order metrics read it; no spool is debited. 0–100 000 g.
    filament_used_grams?: number | null;
  }) =>
    request<Archive>(`/archives/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  toggleFavorite: (id: number) =>
    request<Archive>(`/archives/${id}/favorite`, { method: 'POST' }),
  /** «Checked, no defects»: marks the result as looked at; records no defects. */
  markArchiveOutcomeChecked: (id: number) =>
    request<Archive>(`/archives/${id}/outcome-checked`, { method: 'POST' }),
  deleteArchive: (id: number) =>
    request<void>(`/archives/${id}`, { method: 'DELETE' }),
  // Pre-flight for the delete-confirm modal (#1734): how many queue items are
  // backed by this archive, and whether any are mid-print (which blocks the
  // delete with a 409). A multi-plate "Send All" (#1733) backs one archive
  // with N per-plate queue items.
  getArchiveDeleteImpact: (id: number) =>
    request<{ related_queue_items: number; currently_printing: number }>(
      `/archives/${id}/delete-impact`
    ),
  getArchiveStats: (options?: { dateFrom?: string; dateTo?: string }) => {
    const params = new URLSearchParams();
    if (options?.dateFrom) params.set('date_from', options.dateFrom);
    if (options?.dateTo) params.set('date_to', options.dateTo);
    const qs = params.toString();
    return request<ArchiveStats>(`/statistics/overview${qs ? `?${qs}` : ''}`);
  },
  // Tag management
  getTags: () => request<TagInfo[]>('/archives/tags'),
  renameTag: (oldName: string, newName: string) =>
    request<{ affected: number }>(`/archives/tags/${encodeURIComponent(oldName)}`, {
      method: 'PUT',
      body: JSON.stringify({ new_name: newName }),
    }),
  deleteTag: (name: string) =>
    request<{ affected: number }>(`/archives/tags/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),
  recalculateCosts: () =>
    request<{ message: string; updated: number; preserved?: number }>('/statistics/recalculate-costs', { method: 'POST' }),
  // A preview unless `dry_run` is false — see RepriceUsageModal.
  repriceUsage: (body: UsageRepriceRequest) =>
    request<UsageRepriceResult>('/statistics/reprice-usage', { method: 'POST', body: JSON.stringify(body) }),
  getFailureAnalysis: (options?: { days?: number; dateFrom?: string; dateTo?: string; printerId?: number; projectId?: number }) => {
    const params = new URLSearchParams();
    if (options?.days) params.set('days', String(options.days));
    if (options?.dateFrom) params.set('date_from', options.dateFrom);
    if (options?.dateTo) params.set('date_to', options.dateTo);
    if (options?.printerId) params.set('printer_id', String(options.printerId));
    if (options?.projectId) params.set('project_id', String(options.projectId));
    const qs = params.toString();
    return request<FailureAnalysis>(`/statistics/failures${qs ? `?${qs}` : ''}`);
  },
  compareArchives: (archiveIds: number[]) =>
    request<ArchiveComparison>(`/archives/compare?archive_ids=${archiveIds.join(',')}`),
  findSimilarArchives: (archiveId: number, limit = 10) =>
    request<SimilarArchive[]>(`/archives/${archiveId}/similar?limit=${limit}`),
  // The export holds what the list shows: the same filter builder, no paging.
  createArchiveExportLink: (params: ArchiveListParams, options: TableExportOptions) =>
    request<ExportLink>('/archives/export/link', {
      method: 'POST',
      body: JSON.stringify({ ...searchParamsBody(archiveFilterSearchParams(params)), ...options }),
    }),
  exportStats: async (options?: {
    format?: 'csv' | 'xlsx';
    days?: number;
    printerId?: number;
    projectId?: number;
  }): Promise<{ blob: Blob; filename: string }> => {
    const params = new URLSearchParams();
    if (options?.format) params.set('format', options.format);
    if (options?.days) params.set('days', String(options.days));
    if (options?.printerId) params.set('printer_id', String(options.printerId));
    if (options?.projectId) params.set('project_id', String(options.projectId));

    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/statistics/export?${params}`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }

    const contentDisposition = response.headers.get('Content-Disposition');
    let filename = options?.format === 'xlsx' ? 'stats_export.xlsx' : 'stats_export.csv';
    if (contentDisposition) {
      const match = contentDisposition.match(/filename="?([^"]+)"?/);
      if (match) filename = match[1];
    }

    const blob = await response.blob();
    return { blob, filename };
  },
  getArchiveDuplicates: (id: number) =>
    request<{ duplicates: ArchiveDuplicate[]; count: number }>(`/archives/${id}/duplicates`),
  backfillContentHashes: () =>
    request<{ updated: number; errors: Array<{ id: number; error: string }> }>('/archives/backfill-hashes', {
      method: 'POST',
    }),
  // Stable URL so the browser can cache the thumbnail between renders —
  // pass ``version`` (e.g. archive.created_at) to force a miss after the
  // bytes actually changed. The old ``?v=Date.now()`` footgun made every
  // re-render re-fetch every thumbnail, which turned any background tick
  // (dispatch progress, toast updates) into a thumbnail thrashing storm.
  getArchiveThumbnail: (id: number, version?: string | number) =>
    withMediaToken(`${API_BASE}/archives/${id}/thumbnail${version ? `?v=${encodeURIComponent(String(version))}` : ''}`),
  getArchivePlateThumbnail: (id: number, plateIndex: number) =>
    withMediaToken(`${API_BASE}/archives/${id}/plate-thumbnail/${plateIndex}`),
  getArchiveDownload: (id: number) => `${API_BASE}/archives/${id}/download`,
  downloadArchive: async (id: number, filename?: string): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${id}/download`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const disposition = response.headers.get('Content-Disposition');
    const downloadFilename = parseContentDispositionFilename(disposition) || filename || `archive_${id}.3mf`;
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = downloadFilename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },
  getArchiveGcode: (id: number) => `${API_BASE}/archives/${id}/gcode`,
  getArchivePlatePreview: (id: number) => withMediaToken(`${API_BASE}/archives/${id}/plate-preview`),
  // Same cache-stability policy as ``getArchiveThumbnail``.
  getArchiveTimelapse: (id: number, version?: string | number) =>
    withMediaToken(`${API_BASE}/archives/${id}/timelapse${version ? `?v=${encodeURIComponent(String(version))}` : ''}`),
  // What can be downloaded for a print: its attached video and what its printer still holds.
  getArchiveMediaSources: (id: number, options: { offsetMinutes?: number | null; marginMinutes?: number } = {}) => {
    const params = new URLSearchParams();
    if (options.offsetMinutes != null) params.set('offset_minutes', String(options.offsetMinutes));
    if (options.marginMinutes != null) params.set('margin_minutes', String(options.marginMinutes));
    const query = params.toString();
    return request<ArchiveMediaSources>(`/archives/${id}/media-sources${query ? `?${query}` : ''}`);
  },
  createArchiveDownloadJob: (
    id: number,
    body: {
      assets?: string[];
      remote?: Array<{ printer_id: number; storage: PrinterStorage; path: string; size?: number | null }>;
      as_zip?: boolean;
      filename?: string;
    },
  ) => request<DownloadJob>(`/archives/${id}/media-download-jobs`, { method: 'POST', body: JSON.stringify(body) }),
  listArchiveDownloadJobs: (id: number) => request<{ jobs: DownloadJob[] }>(`/archives/${id}/media-download-jobs`),
  getArchiveDownloadJob: (id: number, jobId: string) =>
    request<DownloadJob>(`/archives/${id}/media-download-jobs/${jobId}`),
  cancelArchiveDownloadJob: (id: number, jobId: string) =>
    request<DownloadJob>(`/archives/${id}/media-download-jobs/${jobId}`, { method: 'DELETE' }),
  mintArchiveDownloadUrl: (id: number, jobId: string, acceptPartial = false) =>
    request<DownloadUrl>(`/archives/${id}/media-download-jobs/${jobId}/download-token`, {
      method: 'POST',
      body: JSON.stringify({ accept_partial: acceptPartial }),
    }),
  scanArchiveTimelapse: (id: number) =>
    request<{
      status: string;
      message: string;
      filename?: string;
      available_files?: Array<{ name: string; path: string; size: number; mtime: string | null }>;
    }>(`/archives/${id}/timelapse/scan`, {
      method: 'POST',
    }),
  selectArchiveTimelapse: (id: number, filename: string) =>
    request<{ status: string; message: string; filename: string }>(
      `/archives/${id}/timelapse/select?filename=${encodeURIComponent(filename)}`,
      { method: 'POST' }
    ),
  deleteArchiveTimelapse: (id: number) =>
    request<{ status: string }>(`/archives/${id}/timelapse`, {
      method: 'DELETE',
    }),
  uploadArchiveTimelapse: async (archiveId: number, file: File): Promise<{ status: string; filename: string }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/timelapse/upload`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  // Timelapse Editor
  getTimelapseInfo: (archiveId: number) =>
    request<{
      duration: number;
      width: number;
      height: number;
      fps: number;
      codec: string;
      file_size: number;
      has_audio: boolean;
    }>(`/archives/${archiveId}/timelapse/info`),
  getTimelapseThumbnails: (archiveId: number, count: number = 10) =>
    request<{
      thumbnails: string[];
      timestamps: number[];
    }>(`/archives/${archiveId}/timelapse/thumbnails?count=${count}`),
  /**
   * Start an edit of the archive's video. Answers at once with a job to follow.
   * The numbers travel in the query string; the music, when there is one, is the
   * request body itself — the server reads it as it arrives and caps it.
   */
  startTimelapseEdit: (
    archiveId: number,
    params: {
      trimStart?: number;
      trimEnd?: number;
      speed?: number;
      saveMode: 'replace' | 'new';
      audioVolume?: number;
      mute?: boolean;
    },
    audioFile?: File,
  ) => {
    const query = new URLSearchParams();
    query.set('trim_start', String(params.trimStart ?? 0));
    if (params.trimEnd !== undefined) query.set('trim_end', String(params.trimEnd));
    query.set('speed', String(params.speed ?? 1));
    query.set('save_mode', params.saveMode);
    query.set('audio_volume', String(params.audioVolume ?? 1));
    query.set('mute', params.mute ? 'true' : 'false');
    if (audioFile) query.set('audio_name', audioFile.name);
    return request<TimelapseEditJob>(`/archives/${archiveId}/timelapse/process?${query.toString()}`, {
      method: 'POST',
      ...(audioFile ? { body: audioFile, headers: { 'Content-Type': 'application/octet-stream' } } : {}),
    });
  },
  listTimelapseEditJobs: (archiveId: number) =>
    request<{ jobs: TimelapseEditJob[] }>(`/archives/${archiveId}/timelapse/edit-jobs`),
  getTimelapseEditJob: (archiveId: number, jobId: string) =>
    request<TimelapseEditJob>(`/archives/${archiveId}/timelapse/edit-jobs/${jobId}`),
  cancelTimelapseEditJob: (archiveId: number, jobId: string) =>
    request<TimelapseEditJob>(`/archives/${archiveId}/timelapse/edit-jobs/${jobId}`, { method: 'DELETE' }),
  deleteTimelapseVariant: (archiveId: number, asset: string) =>
    request<{ status: string }>(`/archives/${archiveId}/timelapse/variants/${encodeURIComponent(asset)}`, {
      method: 'DELETE',
    }),
  // Photos: behind the media token like the archive's other pictures. A
  // notification's {finish_photo_url} no longer points here — it leads to a
  // short-lived copy of its own.
  getArchivePhotoUrl: (archiveId: number, filename: string) =>
    withMediaToken(`${API_BASE}/archives/${archiveId}/photos/${encodeURIComponent(filename)}`),
  uploadArchivePhoto: async (archiveId: number, file: File): Promise<{ status: string; filename: string; photos: string[] }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/photos`, {
      headers,
      method: 'POST',
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  deleteArchivePhoto: (archiveId: number, filename: string) =>
    request<{ status: string; photos: string[] | null }>(`/archives/${archiveId}/photos/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    }),
  // Source 3MF (original slicer project file)
  getSource3mfDownloadUrl: (archiveId: number) =>
    `${API_BASE}/archives/${archiveId}/source`,
  downloadSource3mf: async (archiveId: number): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/source`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const disposition = response.headers.get('Content-Disposition');
    const filename = parseContentDispositionFilename(disposition) || `source_${archiveId}.3mf`;
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },
  getSource3mfForSlicer: (archiveId: number, filename: string) => {
    // Sanitize: slicers url_decode() the entire URL, so / \ ? # in filenames break path routing
    const safe = filename.replace(/[/\\?#]/g, '_');
    return `${API_BASE}/archives/${archiveId}/source/${encodeURIComponent(safe.endsWith('.3mf') ? safe : safe + '.3mf')}`;
  },
  createSourceSlicerToken: (archiveId: number) =>
    request<{ token: string }>(`/archives/${archiveId}/source-slicer-token`, { method: 'POST' }),
  getSourceSlicerDownloadUrl: (archiveId: number, token: string, filename: string) => {
    const safe = filename.replace(/[/\\?#]/g, '_');
    return `${API_BASE}/archives/${archiveId}/source-dl/${token}/${encodeURIComponent(safe.endsWith('.3mf') ? safe : safe + '.3mf')}`;
  },
  uploadSource3mf: async (archiveId: number, file: File): Promise<{ status: string; filename: string }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/source`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  deleteSource3mf: (archiveId: number) =>
    request<{ status: string }>(`/archives/${archiveId}/source`, {
      method: 'DELETE',
    }),
  // F3D (Fusion 360 design file)
  getF3dDownloadUrl: (archiveId: number) =>
    `${API_BASE}/archives/${archiveId}/f3d`,
  downloadF3d: async (archiveId: number): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/f3d`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const disposition = response.headers.get('Content-Disposition');
    const filename = parseContentDispositionFilename(disposition) || `archive_${archiveId}.f3d`;
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },
  uploadF3d: async (archiveId: number, file: File): Promise<{ status: string; filename: string }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/archives/${archiveId}/f3d`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  deleteF3d: (archiveId: number) =>
    request<{ status: string }>(`/archives/${archiveId}/f3d`, {
      method: 'DELETE',
    }),

  // QR Code
  getArchiveQRCodeUrl: (archiveId: number, size = 200) =>
    withMediaToken(`${API_BASE}/archives/${archiveId}/qrcode?size=${size}`),
  getArchiveCapabilities: (id: number) =>
    request<{
      has_model: boolean;
      has_gcode: boolean;
      has_source: boolean;
      // false – the file a slice would take is a print file without a 3D model; the slice door refuses it
      sliceable: boolean;
      build_volume: { x: number; y: number; z: number };
      filament_colors: string[];
    }>(`/archives/${id}/capabilities`),
  getLibraryFileCapabilities: (id: number) =>
    request<{
      has_model: boolean;
      has_gcode: boolean;
      has_source: boolean;
      build_volume: { x: number; y: number; z: number };
      filament_colors: string[];
      // a STEP file's view mesh, by the server's one reader (spec step-3d-viewer-mesh §6); absent for others
      view_mesh?: ViewMeshState;
    }>(`/library/files/${id}/capabilities`),
  // Project Page
  getArchiveProjectPage: (id: number) =>
    request<{
      title: string | null;
      description: string | null;
      designer: string | null;
      designer_user_id: string | null;
      license: string | null;
      copyright: string | null;
      creation_date: string | null;
      modification_date: string | null;
      origin: string | null;
      profile_title: string | null;
      profile_description: string | null;
      profile_cover: string | null;
      profile_user_id: string | null;
      profile_user_name: string | null;
      design_model_id: string | null;
      design_profile_id: string | null;
      design_region: string | null;
      model_pictures: Array<{ name: string; path: string; url: string }>;
      profile_pictures: Array<{ name: string; path: string; url: string }>;
      thumbnails: Array<{ name: string; path: string; url: string }>;
    }>(`/archives/${id}/project-page`),
  updateArchiveProjectPage: (id: number, data: {
    title?: string;
    description?: string;
    designer?: string;
    license?: string;
    copyright?: string;
    profile_title?: string;
    profile_description?: string;
  }) =>
    request(`/archives/${id}/project-page`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  getArchiveProjectImageUrl: (archiveId: number, imagePath: string) =>
    withMediaToken(`${API_BASE}/archives/${archiveId}/project-image/${encodeURIComponent(imagePath)}`),
  getArchiveForSlicer: (id: number, filename: string) => {
    const safe = filename.replace(/[/\\?#]/g, '_');
    return `${API_BASE}/archives/${id}/file/${encodeURIComponent(safe.endsWith('.3mf') ? safe : safe + '.3mf')}`;
  },
  createArchiveSlicerToken: (archiveId: number) =>
    request<{ token: string }>(`/archives/${archiveId}/slicer-token`, { method: 'POST' }),
  // An archive's file is always a 3MF, whatever its print name ends in.
  getArchiveSlicerDownloadUrl: (archiveId: number, token: string, filename: string) =>
    `${API_BASE}/archives/${archiveId}/dl/${token}/${encodeURIComponent(buildSlicerUrlFilename(filename, '3mf'))}`,
  getArchivePlates: (archiveId: number) =>
    request<ArchivePlatesResponse>(`/archives/${archiveId}/plates`),
  getArchiveFilamentRequirements: (
    archiveId: number,
    plateId?: number,
    requestId?: string,
    /** Ask for one entry per project slot instead of only the slots this plate
     * consumes. The slice modal needs it: its filament list is positional, so a
     * source whose only used slot is 4 must still present four rows or the
     * user's pick binds to slot 1 (#2712). Print-time AMS matching must NOT set
     * this — it wants the used-only list. */
    fullSlots?: boolean,
  ) => {
    // request_id flows to the sidecar's preview-slice fallback so the
    // SliceModal's inline spinner can poll matching live progress.
    const params = new URLSearchParams();
    if (plateId !== undefined) params.set('plate_id', String(plateId));
    if (requestId !== undefined) params.set('request_id', requestId);
    if (fullSlots) params.set('full_slots', 'true');
    const qs = params.toString();
    return request<{
      archive_id: number;
      filename: string;
      plate_id: number | null;
      filaments: Array<{
        slot_id: number;
        type: string;
        color: string;
        used_grams: number;
        used_meters: number;
        used_in_plate?: boolean;
        filament_type?: string;
      }>;
      track_switch_plan?: TrackSwitchPlan | null;
      object_slot_settings?: ObjectSlotSettings[];
      project_slot_settings?: ProjectSlotSettings;
      // The plate's mixes (G01·Н §8): never a row of ``filaments``, never mapped to a tray.
      mixed_filaments?: MixedFilament[];
    } & ProjectMixFields>(`/archives/${archiveId}/filament-requirements${qs ? `?${qs}` : ''}`);
  },
  retryArchiveDownload: (archiveId: number) =>
    request<{
      status: 'recovered' | 'already_has_file' | 'in_progress' | 'failed' | 'error';
      recovered: boolean;
      message: string;
    }>(`/archives/${archiveId}/retry-download`, { method: 'POST' }),
  /** Complete an archive that has no print file with the sliced 3MF it printed. */
  attachPrintFile: (archiveId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<{ status: 'attached'; filename: string }>(`/archives/${archiveId}/print-file`, formData);
  },
  reprintArchive: (
    archiveId: number,
    printerId: number,
    options?: {
      plate_id?: number;
      plate_name?: string;
      ams_mapping?: number[];
      /** Rack position per filament group on an H2C (upstream #1784). */
      nozzle_rack_choice?: Record<number, number>;
      feed_policy?: FeedPolicy;
      force_color_match?: boolean;
      allow_base_material_match?: boolean;
      /** The operator pointed at these trays (see PrintQueueItemCreate). */
      manual_mapping?: boolean;
      filament_overrides?: AutoQueueFilamentOverride[];
      timelapse?: boolean;
      bed_levelling?: CalibrationMode;
      flow_cali?: CalibrationMode;
      layer_inspect?: boolean;
      use_ams?: boolean;
      nozzle_offset_cali?: CalibrationMode;
      mesh_mode_fast_check?: boolean;
      execute_swap_macros?: boolean;
      swap_macro_events?: string[] | null;
      selected_macro_ids?: number[] | null;
      quantity?: number;
      /** `false` prints it without the archive's order — an explicit choice (WS-13 E13 ARC-08). */
      keep_order?: boolean;
    }
  ) =>
    request<BackgroundDispatchResponse>(
      `/archives/${archiveId}/reprint?printer_id=${printerId}`,
      {
        method: 'POST',
        headers: options ? { 'Content-Type': 'application/json' } : undefined,
        body: options ? JSON.stringify(options) : undefined,
      }
    ),
  // Settings
  getSettings: () => request<AppSettings>('/settings/'),
  // Curated, non-sensitive UI-rendering settings — readable without
  // SETTINGS_READ so pages like Printers render correctly for non-admin
  // operators (#1293). Returns a subset of AppSettings (UI fields only).
  getUiPreferences: () => request<Partial<AppSettings>>('/settings/ui-preferences'),
  getDefaultSidebarOrder: () => request<{ default_sidebar_order: string }>('/settings/default-sidebar-order'),
  updateSettings: (data: AppSettingsUpdate) =>
    request<AppSettings>('/settings/', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  getMQTTStatus: () => request<MQTTStatus>('/settings/mqtt/status'),
  getPandaBreathStatus: () => request<PandaBreathStatus>('/settings/panda-breath/status'),
  resetSettings: () =>
    request<AppSettings>('/settings/reset', { method: 'POST' }),
  exportBackup: async (): Promise<{ blob: Blob; filename: string; residualObjects?: number }> => {
    // New simplified backup - complete database + all files
    const url = `${API_BASE}/settings/backup`;
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(url, { headers });

    // A refusal (409 while a backup or restore runs) says why in its JSON body: never show the body itself.
    if (!response.ok) throw await backupDownloadRefusal(response);

    // Get filename from Content-Disposition header
    const contentDisposition = response.headers.get('Content-Disposition');
    let filename = 'bamdude-backup.zip';
    if (contentDisposition) {
      const match = contentDisposition.match(/filename=([^;]+)/);
      if (match) filename = match[1].trim();
    }

    const blob = await response.blob();
    const residualObjects = Number(response.headers.get('X-BamDude-Schema-Residual-Objects') || '0');
    return { blob, filename, ...(Number.isSafeInteger(residualObjects) && residualObjects > 0 ? { residualObjects } : {}) };
  },
  importBackup: async (file: File, calibrationReceipt?: string): Promise<BackupRestoreResult> => {
    // New simplified restore - replaces database + all directories
    const formData = new FormData();
    formData.append('file', file);
    if (calibrationReceipt) {
      formData.append('accept_calibration_residual', 'true');
      formData.append('calibration_receipt', calibrationReceipt);
    }
    const url = `${API_BASE}/settings/restore`;
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(url, {
      method: 'POST',
      headers,
      body: formData,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      // A refusal is {detail: {error, message}} or {detail: "sentence"} — never the success shape.
      const detail = (body as { detail?: unknown }).detail;
      const structured = detail && typeof detail === 'object' ? (detail as { error?: unknown; message?: unknown; receipt?: unknown; duplicate_groups?: unknown }) : null;
      const message = structured && typeof structured.message === 'string' ? structured.message : typeof detail === 'string' ? detail : '';
      const code = structured && typeof structured.error === 'string' ? structured.error : undefined;
      return {
        success: false, message, ...(code ? { code } : {}),
        ...(code === 'calibration_restore_confirmation_required' && typeof structured?.receipt === 'string'
          && typeof structured.duplicate_groups === 'number' && Number.isSafeInteger(structured.duplicate_groups)
          && structured.duplicate_groups > 0
          ? { receipt: structured.receipt, duplicateGroups: structured.duplicate_groups } : {}),
      };
    }
    return body as { success: boolean; message: string; code?: string };
  },
  optimizeDatabase: () =>
    request<{ success: boolean; message: string; db_size: number; wal_size: number }>('/settings/optimize-db', { method: 'POST' }),
  checkFfmpeg: () =>
    request<{ installed: boolean; path: string | null }>('/settings/check-ffmpeg'),
  getNetworkInterfaces: () =>
    request<{ interfaces: NetworkInterface[] }>('/settings/network-interfaces'),

  // Cloud
  getCloudStatus: () => request<CloudAuthStatus>('/cloud/status'),

  // Token-authenticated Cam Wall feed (upstream #2531). One call for the whole
  // wall — a kiosk polls on a fixed interval with no WebSocket to invalidate it.
  getCamWallPrinters: (token: string) =>
    request<CamWallPrinter[]>(`/camwall/printers?token=${encodeURIComponent(token)}`),

  // Token-authenticated streaming-overlay feed (upstream #2613). OBS — or any
  // embed with no login session — loads /overlay/{id}?token=... and this backs
  // it. Auth is always on here, so the token is always required.
  // `viewer` is the id the overlay gave the stream it draws: with it the
  // feed's `camera` also says whether THAT stream is still attached.
  getOverlayStatus: (printerId: number, token: string, viewer?: string) =>
    request<OverlayStatus>(
      `/printers/${printerId}/overlay-status?${viewer ? `viewer=${encodeURIComponent(viewer)}&` : ''}token=${encodeURIComponent(token)}`,
    ),
  // The installation's logo for the stream overlay (`logo=1`). One per
  // installation; uploading and removing it needs `settings:update`.
  getOverlayLogoInfo: () => request<OverlayLogoInfo>('/settings/overlay-logo/info'),
  uploadOverlayLogo: (file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<OverlayLogoInfo>('/settings/overlay-logo', formData);
  },
  deleteOverlayLogo: () => request<OverlayLogoInfo>('/settings/overlay-logo', { method: 'DELETE' }),
  /** The saved logo for a signed-in page, as a blob (the route needs the session's header). */
  getOverlayLogo: (revision: string) =>
    fetchAuthorizedBlob(`${API_BASE}/settings/overlay-logo?v=${encodeURIComponent(revision)}`),
  /** The logo's address for an overlay opened with a token (OBS has no session).
   *  ⚠️ The revision goes in BEFORE the token: appended after, a second
   *  parameter would land inside the token's value. With the current revision
   *  in the address the server lets the browser keep the picture. */
  overlayLogoUrl: (revision: string, token: string) =>
    `${API_BASE}/overlay-branding/logo?v=${encodeURIComponent(revision)}&token=${encodeURIComponent(token)}`,
  /** The logo's bytes for an overlay opened with a token. No header is sent:
   *  the token in the address is the whole credential, as on the status feed. */
  getOverlayLogoWithToken: async (revision: string, token: string): Promise<Blob> => {
    const response = await fetch(api.overlayLogoUrl(revision, token));
    if (!response.ok) throw new ApiError(`HTTP ${response.status}`, response.status);
    return response.blob();
  },
  // A CONFIRMED binding change starts a new preset-catalogue context
  // (utils/presetContext): a list read under the old link is never reused.
  // A pending answer — a verification code still to come — changes nothing.
  cloudLogin: async (email: string, password: string, region = 'global') => {
    const result = await request<CloudLoginResponse>('/cloud/login', {
      method: 'POST',
      body: JSON.stringify({ email, password, region }),
    });
    if (result.success && !result.needs_verification) bumpPresetContext();
    return result;
  },
  cloudVerify: async (email: string, code: string, tfaKey?: string, region: string = 'global') => {
    const result = await request<CloudLoginResponse>('/cloud/verify', {
      method: 'POST',
      body: JSON.stringify({ email, code, tfa_key: tfaKey, region }),
    });
    if (result.success) bumpPresetContext();
    return result;
  },
  cloudSetToken: async (access_token: string, region: string = 'global') => {
    const result = await request<CloudAuthStatus>('/cloud/token', {
      method: 'POST',
      body: JSON.stringify({ access_token, region }),
    });
    bumpPresetContext();
    return result;
  },
  cloudLogout: async () => {
    const result = await request<{ success: boolean }>('/cloud/logout', { method: 'POST' });
    if (result.success) bumpPresetContext();
    return result;
  },

  // Orca Cloud — RFC 8628 device pairing. deviceStart() returns a short
  // user_code + verification link; the user approves it in their Orca Cloud
  // settings while the frontend polls devicePoll() every `interval` seconds
  // until the status flips to 'complete' (or a terminal deny/expire). The
  // device_code itself never reaches the browser — it stays server-side.
  orcaCloudDeviceStart: () =>
    request<OrcaDeviceStartResponse>('/orca-cloud/device/start', {
      method: 'POST',
    }),
  drukarmyStatus: () => request<DrukArmyStatus>('/drukarmy/status'),
  drukarmyDeviceStart: () => request<DrukArmyStatus>('/drukarmy/device/start', { method: 'POST' }),
  drukarmyDevicePoll: () => request<{ status: DrukArmyPollStatus }>('/drukarmy/device/poll', { method: 'POST' }),
  drukarmyDeviceCancel: () => request<DrukArmyStatus>('/drukarmy/device/cancel', { method: 'POST' }),
  drukarmyAccount: () => request<DrukArmyStatus>('/drukarmy/account'),
  drukarmyDisconnect: () =>
    request<{ success: boolean; revoked: boolean }>('/drukarmy/disconnect', { method: 'POST' }),
  drukarmyRequests: (search: URLSearchParams) => request<DrukArmyRequestPage>(`/drukarmy/requests?${search}`),
  drukarmyRequestFilters: (section: string) =>
    request<DrukArmyRequestFilters>(`/drukarmy/requests/filters?${new URLSearchParams({ section })}`),
  drukarmyRequest: (id: number) => request<DrukArmyRequestDetail>(`/drukarmy/requests/${id}`),
  /** The request an order was made of, as DrukArmy shows it now to who asks; also when it recruits no more. */
  drukarmyOrderRequest: (orderId: number) => request<DrukArmyRequestDetail>(`/drukarmy/orders/${orderId}/request`),
  /** Null – a take of this code makes a new product. */
  drukarmyProduct: (code: string) =>
    request<DrukArmyKnownProduct | null>(`/drukarmy/product?${new URLSearchParams({ code })}`),
  /** `known` – the takes of this request the person was told of and takes more beside. */
  drukarmyTake: (id: number, wanted: DrukArmyLineWish & { quantity: number; known: number[] }) =>
    request<DrukArmyTakeResult>(`/drukarmy/requests/${id}/take`, { method: 'POST', body: JSON.stringify(wanted) }),
  drukarmyTakes: () => request<DrukArmyUnorderedTake[]>('/drukarmy/takes'),
  drukarmyLinkOptions: () => request<DrukArmyLinkOption[]>('/drukarmy/takes/link-options'),
  drukarmyLink: (take: DrukArmyUnorderedTake, option: DrukArmyLinkOption) =>
    request<DrukArmyTakeResult>(`/drukarmy/takes/${take.take_id}/link`, {
      method: 'POST',
      body: JSON.stringify({
        request_id: take.request_id,
        reserved: take.reserved,
        shipped: take.shipped,
        project_id: option.project_id,
        line_id: option.line_id,
        product_id: option.product_id,
        issued: option.issued,
        quantity: option.quantity,
      }),
    }),
  drukarmyOrderTake: (takeId: number, wish: DrukArmyLineWish) =>
    request<DrukArmyTakeResult>(`/drukarmy/takes/${takeId}/order`, { method: 'POST', body: JSON.stringify(wish) }),
  /** Gives back what is not shipped of a take. The order stays. */
  drukarmyRefuse: (takeId: number) => request<void>(`/drukarmy/takes/${takeId}/refuse`, { method: 'POST' }),
  /** Null for an order that came from elsewhere. */
  drukarmyOrder: (orderId: number) => request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}`),
  /** The same, once DrukArmy has said how the take stands now. Only for who took the request. */
  drukarmyReadOrder: (orderId: number) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/read`, { method: 'POST' }),
  /** `here` – both sides become the order's quantity, `there` – DrukArmy's; `ours` and `theirs` as they are shown. */
  drukarmyDecide: (orderId: number, decision: { side: 'here' | 'there'; ours: number; theirs: number }) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/quantity`, { method: 'POST', body: JSON.stringify(decision) }),
  drukarmyProlong: (orderId: number) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/prolong`, { method: 'POST' }),
  /** Closes the take of a completed order with what was shipped; the numbers as they are shown. */
  drukarmyClose: (orderId: number, shown: { reserved: number; shipped: number }) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/close`, { method: 'POST', body: JSON.stringify(shown) }),
  /** Brings a cancelled take back with the order's quantity, `ours` as it is shown. */
  drukarmyRestore: (orderId: number, ours: number) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/restore`, { method: 'POST', body: JSON.stringify({ ours }) }),
  /** Read at DrukArmy each time; null – it does not say. `pressed`: after a restore nothing is asked otherwise. */
  drukarmyRecipient: (orderId: number, pressed = false) =>
    request<DrukArmyRecipient | null>(`/drukarmy/orders/${orderId}/recipient${pressed ? '?pressed=true' : ''}`),
  /** Reports a dispatch note that has no report. */
  drukarmyReport: (orderId: number, body: DrukArmyReportBody & { issue_id: number }) =>
    request<{ report_id: number }>(`/drukarmy/orders/${orderId}/reports`, { method: 'POST', body: JSON.stringify(body) }),
  drukarmySticker: (reportId: number) => fetchAuthorizedBlob(`${API_BASE}/drukarmy/reports/${reportId}/sticker.pdf`),
  drukarmyReportRetry: (reportId: number) => request<void>(`/drukarmy/reports/${reportId}/retry`, { method: 'POST' }),
  /** A `waybill` left out stays as it is. */
  drukarmyReportChange: (reportId: number, body: DrukArmyReportBody & { waybill?: string | null }) =>
    request<void>(`/drukarmy/reports/${reportId}/change`, { method: 'POST', body: JSON.stringify(body) }),
  /** The waybill goes in the comment, and the dispatch note keeps it. */
  drukarmyReportWithoutWaybill: (reportId: number) =>
    request<void>(`/drukarmy/reports/${reportId}/without-waybill`, { method: 'POST' }),
  /** The dispatch note stays without a report. */
  drukarmyReportDrop: (reportId: number) => request<void>(`/drukarmy/reports/${reportId}/drop`, { method: 'POST' }),
  /** Is the report `site_report` made on the site this one? If not, this one is sent. */
  drukarmyReportAnswer: (reportId: number, said: { site_report: number; same: boolean }) =>
    request<void>(`/drukarmy/reports/${reportId}/answer`, { method: 'POST', body: JSON.stringify(said) }),
  /** The parcel reported on the site is this dispatch note. */
  drukarmyReportNote: (reportId: number, issueId: number) =>
    request<void>(`/drukarmy/reports/${reportId}/note`, { method: 'POST', body: JSON.stringify({ issue_id: issueId }) }),
  drukarmyAddPhoto: (orderId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<DrukArmyPhoto>(`/drukarmy/orders/${orderId}/photos`, formData);
  },
  /** What comes back is being processed: the page reads how far it is. */
  drukarmyAddVideo: (orderId: number, file: File, on: FollowedUpload) =>
    sendFile<DrukArmyPhoto>(`/drukarmy/orders/${orderId}/videos?${new URLSearchParams({ name: file.name })}`, file, on),
  /** Reads the take at DrukArmy first. Refused with `drukarmy_sample_not_needed` when nobody waits for one. */
  drukarmySampleWindow: (orderId: number) => request<DrukArmySampleWindow>(`/drukarmy/orders/${orderId}/sample`),
  drukarmySampleKit: (orderId: number) => request<DrukArmySampleKit>(`/drukarmy/orders/${orderId}/sample-kit`),
  drukarmySample: (orderId: number, body: DrukArmySampleBody) =>
    request<{ sample_id: number }>(`/drukarmy/orders/${orderId}/samples`, { method: 'POST', body: JSON.stringify(body) }),
  drukarmySampleRetry: (sampleId: number) => request<void>(`/drukarmy/samples/${sampleId}/retry`, { method: 'POST' }),
  drukarmySampleChange: (sampleId: number, body: DrukArmySampleBody) =>
    request<void>(`/drukarmy/samples/${sampleId}/change`, { method: 'POST', body: JSON.stringify(body) }),
  /** Sends no more of it. When nothing of it went, its files belong to no test print again. */
  drukarmySampleDrop: (sampleId: number) => request<void>(`/drukarmy/samples/${sampleId}/drop`, { method: 'POST' }),
  drukarmyDeletePhoto: (photoId: number) => request<void>(`/drukarmy/photos/${photoId}`, { method: 'DELETE' }),
  drukarmyPhotoUrl: (photoId: number, small = false) =>
    withMediaToken(`${API_BASE}/drukarmy/photos/${photoId}${small ? '?small=true' : ''}`),
  drukarmyResumeSync: () => request<void>('/drukarmy/sync/resume', { method: 'POST' }),
  /** Loads what is missing; `newer` – and what DrukArmy has changed since, as new versions. */
  drukarmyLoadFiles: (orderId: number, newer: boolean) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/files${newer ? '?newer=true' : ''}`, { method: 'POST' }),
  /** Asks PrintArmy for the list of files: how it differs from the order now. Only for who took the request. */
  drukarmyReadFileChanges: (orderId: number) =>
    request<DrukArmyFileChanges>(`/drukarmy/orders/${orderId}/file-changes/read`, { method: 'POST' }),
  /** What the ticked changes would make of the order; nothing is written. */
  drukarmyPreviewFileChanges: (orderId: number, choice: DrukArmyFileChoice) =>
    request<DrukArmyFileResult>(`/drukarmy/orders/${orderId}/file-changes/preview`, { method: 'POST', body: JSON.stringify(choice) }),
  /** Makes them; the rest of the shown changes are declined. */
  drukarmyApplyFileChanges: (orderId: number, choice: DrukArmyFileChoice) =>
    request<DrukArmyOrder | null>(`/drukarmy/orders/${orderId}/file-changes`, { method: 'POST', body: JSON.stringify(choice) }),
  drukarmyFolder: () => request<DrukArmyFolderSetting>('/drukarmy/settings'),
  drukarmyChooseFolder: (choice: Pick<DrukArmyFolderSetting, 'kind' | 'folder_id'>) =>
    request<DrukArmyFolderSetting>('/drukarmy/settings', { method: 'PUT', body: JSON.stringify(choice) }),
  drukarmyPictureUrl: (key: string) => withMediaToken(`${API_BASE}/drukarmy/pictures/${key}`),
  threedfpDeviceStart: () =>
    request<ThreeDfpDeviceStartResponse>('/threedfp/device/start', { method: 'POST' }),
  threedfpDevicePoll: () =>
    request<{ status: ThreeDfpDevicePollStatus; connected: boolean }>('/threedfp/device/poll', { method: 'POST' }),
  threedfpStatus: () => request<ThreeDfpStatusResponse>('/threedfp/status'),
  threedfpAccount: () => request<ThreeDfpAccount>('/threedfp/account'),
  threedfpDisconnect: () => request<{ success: boolean }>('/threedfp/disconnect', { method: 'POST' }),
  threedfpLookup: (query: string) =>
    request<{ results: ThreeDfpFilament[] }>(`/threedfp/lookup?q=${encodeURIComponent(query)}`),
  threedfpGetFilament: (id: number) => request<ThreeDfpFilament>(`/threedfp/filaments/${id}`),
  getThreedfpSpoolLink: (inventory: ThreeDfpInventory, spoolId: number) =>
    request<{ filament_id: number | null }>(`/threedfp/spool-links/${inventory}/${spoolId}`),
  setThreedfpSpoolLink: (inventory: ThreeDfpInventory, spoolId: number, filamentId: number | null) =>
    request<{ filament_id: number | null }>(`/threedfp/spool-links/${inventory}/${spoolId}`, {
      method: 'PUT',
      body: JSON.stringify({ filament_id: filamentId }),
    }),
  orcaCloudDevicePoll: async () => {
    const result = await request<OrcaDevicePollResponse>('/orca-cloud/device/poll', {
      method: 'POST',
    });
    // `authorization_pending` / `slow_down` answer too; only a pairing is a change.
    if (result.connected) bumpPresetContext();
    return result;
  },
  orcaCloudStatus: () =>
    request<OrcaAuthStatusResponse>('/orca-cloud/status'),
  orcaCloudLogout: async () => {
    const result = await request<{ success: boolean }>('/orca-cloud/logout', { method: 'POST' });
    if (result.success) bumpPresetContext();
    return result;
  },
  orcaCloudListProfiles: () =>
    request<OrcaProfileListResponse>('/orca-cloud/profiles'),
  orcaCloudGetProfile: (id: string) =>
    request<OrcaProfileDetail>(`/orca-cloud/profiles/${id}`),

  // Kotushkin — connect (admin) and read filament prices (inventory:read).
  kotushkinStatus: () => request<KotushkinStatus>('/kotushkin/status'),
  kotushkinDeviceStart: () =>
    request<KotushkinPairing>('/kotushkin/device/start', { method: 'POST' }),
  kotushkinDevicePoll: () =>
    request<KotushkinPollResponse>('/kotushkin/device/poll', { method: 'POST' }),
  kotushkinDeviceCancel: () =>
    request<{ success: boolean }>('/kotushkin/device/cancel', { method: 'POST' }),
  kotushkinDisconnect: () =>
    request<{ success: boolean }>('/kotushkin/disconnect', { method: 'POST' }),
  kotushkinSearch: (q: string, page = 0) =>
    request<{ total: number | null; page: number | null; items: KotushkinSearchItem[] }>(
      `/kotushkin/search?${new URLSearchParams({ q, page: String(page) })}`,
    ),
  kotushkinItem: (id: number) => request<KotushkinItem>(`/kotushkin/items/${id}`),

  // Cloud Link — the six calls the settings panel makes, all behind
  // `cloud_link:manage`. Every mutating one answers with the FULL status
  // rather than an acknowledgement: a save changes several of the fields the
  // panel is already displaying, so a caller that had to re-fetch would show a
  // stale link for one round trip and the wrong one if the re-fetch failed.
  // ⚠️ `pairCloudLink` blocks for up to ~15 s — it is a synchronous HTTPS call
  // to the portal, with no job to poll.
  getCloudLinkStatus: () => request<CloudLinkStatus>('/cloud-link/status'),
  pairCloudLink: (pairing_code: string, portal_url?: string) =>
    request<CloudLinkStatus>('/cloud-link/pair', {
      method: 'POST',
      // `portal_url` is omitted rather than sent as null when the user left the
      // advanced field alone: absent means "keep the saved portal", and the
      // backend reads absence, not emptiness.
      body: JSON.stringify(portal_url ? { pairing_code, portal_url } : { pairing_code }),
    }),
  unpairCloudLink: () =>
    request<CloudLinkStatus>('/cloud-link/unpair', { method: 'POST' }),
  /** For a farm paired before the portal counted places; pairing asks by itself. */
  agreeCloudLinkSerials: () =>
    request<CloudLinkStatus>('/cloud-link/agree-serials', { method: 'POST' }),
  /** Replaces the allowlist wholesale — an empty array means "publish nothing". */
  setCloudLinkPublishSet: (printer_ids: number[]) =>
    request<CloudLinkStatus>('/cloud-link/publish-set', {
      method: 'PUT',
      body: JSON.stringify({ printer_ids }),
    }),
  setCloudLinkEnabled: (enabled: boolean) =>
    request<CloudLinkStatus>('/cloud-link/enabled', {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    }),
  getCloudLinkAudit: (page = 1, pageSize = 20) =>
    request<CloudLinkAuditPage>(`/cloud-link/audit?page=${page}&page_size=${pageSize}`),
  getCloudSettings: (version = '02.04.00.70') =>
    request<SlicerSettingsResponse>(`/cloud/settings?version=${version}`),
  getBuiltinFilaments: () =>
    request<BuiltinFilament[]>('/cloud/builtin-filaments'),
  getFilamentIdMap: () =>
    request<Record<string, string>>('/cloud/filament-id-map'),

  /** Material-disambiguated hex→name lookup. Same hex can map to different
   *  catalog names depending on material (e.g. #000000 is "Charcoal" in PLA
   *  Matte but "Black" in PLA Basic). The flat ``/inventory/colors/map``
   *  collapses these to the first hit; this endpoint preserves the material
   *  context. Returns ``{color_name: null}`` when the hex isn't in the
   *  catalog at all. #1718. */
  getColorByMaterial: (hex: string, material?: string) => {
    const params = new URLSearchParams({ hex });
    if (material) params.set('material', material);
    return request<{ color_name: string | null }>(
      `/inventory/colors/by-material?${params.toString()}`,
    );
  },

  // MakerWorld URL-paste import flow (B.5 — Phase 5/6 of 0.5.x cycle).
  getMakerworldStatus: () =>
    request<MakerworldStatus>('/makerworld/status'),
  resolveMakerworldUrl: (url: string) =>
    request<MakerworldResolvedModel>('/makerworld/resolve', {
      method: 'POST',
      body: JSON.stringify({ url }),
    }),
  getMakerworldRecentImports: (limit = 10) =>
    request<MakerworldRecentImport[]>(`/makerworld/recent-imports?limit=${limit}`),
  getMakerworldImports: (params: MakerworldImportsListParams = {}) => {
    const qs = new URLSearchParams();
    if (params.page) qs.set('page', String(params.page));
    if (params.per_page) qs.set('per_page', String(params.per_page));
    if (params.search) qs.set('search', params.search);
    if (params.sort_by) qs.set('sort_by', params.sort_by);
    return request<MakerworldImportsPage>(`/makerworld/imports?${qs}`);
  },
  getMakerworldImportCoverUrl: (libraryFileId: number, variant = false) =>
    withMediaToken(`${API_BASE}/makerworld/imports/${libraryFileId}/${variant ? 'cover-variant' : 'cover'}`),
  importMakerworldInstance: (
    model_id: number,
    instance_id: number | null,
    profile_id?: number | null,
    folder_id?: number | null,
  ) =>
    request<MakerworldImportResponse>('/makerworld/import', {
      method: 'POST',
      body: JSON.stringify({
        model_id,
        instance_id: instance_id ?? null,
        profile_id: profile_id ?? null,
        folder_id: folder_id ?? null,
      }),
    }),
  redownloadMakerworldImport: (libraryFileId: number) =>
    request<MakerworldImportResponse>(`/makerworld/imports/${libraryFileId}/redownload`, {
      method: 'POST',
    }),
  // Manyfold (a model source with a catalogue). Paging and search are the source's.
  getManyfoldStatus: () => request<ModelSourceStatus>('/model-sources/manyfold/status'),
  listManyfoldModels: (query: string, page: number) => {
    const qs = new URLSearchParams({ page: String(page) });
    if (query) qs.set('q', query);
    return request<ModelSourcePage>(`/model-sources/manyfold/models?${qs}`);
  },
  /** A model with all its files; `filesPage` names the page of files whose names and sizes are read (1 when omitted). */
  getManyfoldModel: (modelId: string, filesPage?: number) =>
    request<ModelSourceModel>(
      `/model-sources/manyfold/models/${encodeURIComponent(modelId)}` +
        (filesPage === undefined ? '' : `?${new URLSearchParams({ files_page: String(filesPage) })}`),
    ),
  getManyfoldPreviewUrl: (modelId: string) =>
    withMediaToken(`${API_BASE}/model-sources/manyfold/models/${encodeURIComponent(modelId)}/preview`),
  importManyfoldFile: (model_id: string, file_id: string, folder_id?: number | null) =>
    request<ModelSourceImportResponse>('/model-sources/manyfold/import', {
      method: 'POST',
      body: JSON.stringify({ model_id, file_id, folder_id: folder_id ?? null }),
    }),
  getManyfoldConnection: () => request<ManyfoldConnection>('/model-sources/manyfold/connection'),
  saveManyfoldConnection: (draft: ManyfoldConnectionDraft) =>
    request<ManyfoldConnection>('/model-sources/manyfold/connection', { method: 'PUT', body: JSON.stringify(draft) }),
  testManyfoldConnection: (draft: ManyfoldConnectionDraft) =>
    request<ManyfoldConnectionTest>('/model-sources/manyfold/connection/test', {
      method: 'POST',
      body: JSON.stringify(draft),
    }),
  getCloudSettingDetail: (settingId: string) =>
    request<SlicerSettingDetail>(`/cloud/settings/${settingId}`),
  createCloudSetting: (data: SlicerSettingCreate) =>
    request<SlicerSettingDetail & { references_left_behind?: string[] }>('/cloud/settings', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateCloudSetting: (settingId: string, data: SlicerSettingUpdate) =>
    // An edit is a new copy under a new id; `references_left_behind` names what still names the old one.
    request<SlicerSettingDetail & { references_left_behind?: string[] }>(`/cloud/settings/${settingId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteCloudSetting: (settingId: string) =>
    request<SlicerSettingDeleteResponse>(`/cloud/settings/${settingId}`, {
      method: 'DELETE',
    }),
  getCloudDevices: () => request<CloudDevice[]>('/cloud/devices'),
  getCloudFields: (presetType: 'filament' | 'print' | 'process' | 'printer') =>
    request<FieldDefinitionsResponse>(`/cloud/fields/${presetType}`),
  getAllCloudFields: () =>
    request<Record<string, FieldDefinitionsResponse>>('/cloud/fields'),
  // includeContent=true is the calibration wizard's opt-in: it asks the
  // backend to also fetch cloud preset CONTENT (bed/nozzle/max-vol-speed).
  // Plain calls (tray tooltips, slot cards) resolve names from the local
  // catalog with zero cloud round-trips.
  getFilamentInfo: (settingIds: string[], includeContent = false) =>
    request<
      Record<
        string,
        {
          name: string;
          k: number | null;
          // Optional fields populated for cloud-resolved presets — used by
          // the calibration wizard to auto-fill bed / nozzle / max-vol-
          // speed from the operator's picked filament preset instead of
          // making them type the values manually.
          nozzle_temperature?: number;
          hot_plate_temp?: number;
          filament_max_volumetric_speed?: number;
        }
      >
    >(`/cloud/filament-info?include_content=${includeContent}`, {
      method: 'POST',
      body: JSON.stringify(settingIds),
    }),

  // Smart Plugs
  // The relay's state after mains power returns (ZCL StartUpOnOff) — read
  // from / written to the device itself, zigbee plugs only.
  getPlugPowerOnBehavior: (plugId: number) =>
    request<{ mode: 'on' | 'off' | 'previous' | null; supported: boolean }>(
      `/smart-plugs/${plugId}/power-on-behavior`,
    ),
  setPlugPowerOnBehavior: (plugId: number, mode: 'on' | 'off' | 'previous') =>
    request<{ mode: 'on' | 'off' | 'previous'; supported: boolean }>(
      `/smart-plugs/${plugId}/power-on-behavior`,
      { method: 'PUT', body: JSON.stringify({ mode }) },
    ),
  getSmartPlugs: () => request<SmartPlug[]>('/smart-plugs/'),
  getMeterIncidents: () => request<MeterIncident[]>('/smart-plugs/meter-incidents'),
  getSmartPlug: (id: number) => request<SmartPlug>(`/smart-plugs/${id}`),
  getSmartPlugByPrinter: (printerId: number) => cardPlugReads(printerId).then(plugs => plugs.main),
  getScriptPlugsByPrinter: (printerId: number) => cardPlugReads(printerId).then(plugs => plugs.scripts),
  createSmartPlug: (data: SmartPlugCreate) =>
    request<SmartPlug>('/smart-plugs/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateSmartPlug: (id: number, data: SmartPlugUpdate) =>
    request<SmartPlug>(`/smart-plugs/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteSmartPlug: (id: number) =>
    request<void>(`/smart-plugs/${id}`, { method: 'DELETE' }),

  // ---- Zigbee coordinator ---------------------------------------------------
  // No client function for /zigbee/devices/{ieee}/attributes on purpose: it is a
  // by-hand diagnostic (raw device value beside the post-quirk cached one) and
  // an unused export is dead weight.
  getZigbeeStatus: () => request<ZigbeeStatus>('/zigbee/status'),
  getZigbeePorts: () => request<{ ports: ZigbeePort[] }>('/zigbee/ports'),
  getZigbeeDevices: () => request<{ devices: ZigbeeDevice[] }>('/zigbee/devices'),
  getZigbeeSensors: () => request<{ sensors: ZigbeeSensor[] }>('/zigbee/sensors'),
  addZigbeeSensorBinding: (sensorId: number, payload: ZigbeeSensorBindingInput) =>
    request<ZigbeeSensorBinding>(`/zigbee/sensors/${sensorId}/bindings`, {
      method: 'POST', body: JSON.stringify(payload),
    }),
  updateZigbeeSensorBinding: (sensorId: number, bindingId: number, payload: ZigbeeSensorBindingInput) =>
    request<ZigbeeSensorBinding>(`/zigbee/sensors/${sensorId}/bindings/${bindingId}`, {
      method: 'PATCH', body: JSON.stringify(payload),
    }),
  deleteZigbeeSensorBinding: (sensorId: number, bindingId: number) =>
    request<{ deleted: number }>(`/zigbee/sensors/${sensorId}/bindings/${bindingId}`, { method: 'DELETE' }),

  // Standalone camera sources are opaque; only owning editors may test stored URLs.
  getCameras: () => request<Camera[]>('/cameras/'),
  createCamera: (data: CameraCreate) =>
    request<Camera>('/cameras/', { method: 'POST', body: JSON.stringify(data) }),
  updateCamera: (id: number, data: CameraUpdate) =>
    request<Camera>(`/cameras/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteCamera: (id: number) => request<{ deleted: number }>(`/cameras/${id}`, { method: 'DELETE' }),
  testCameraSource: (data: { url: string; camera_type: string }) =>
    request<{ success?: boolean; error?: string }>('/cameras/test', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  testSavedCamera: (id: number, data: CameraUpdate & { source?: 'stream' | 'snapshot' } = {}) =>
    request<{ success?: boolean; error?: string }>(`/cameras/${id}/test`, { method: 'POST', body: JSON.stringify(data) }),
  getCamWallCameras: (token: string) =>
    request<{ id: number; name: string; rotation: number; location_id: number | null }[]>(
      `/camwall/cameras?token=${encodeURIComponent(token)}`,
    ),
  getDeviceSettings: (ieee: string) =>
    request<DeviceSettings>(`/zigbee/devices/${encodeURIComponent(ieee)}/settings`),
  updateDeviceSettings: (
    ieee: string,
    payload: {
      reporting?: Record<string, Partial<DeviceSettingsTarget>>;
      poll_seconds?: number;
      stale_after_seconds?: number;
    },
  ) =>
    request<DeviceSettings>(`/zigbee/devices/${encodeURIComponent(ieee)}/settings`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  // Drops this device's overrides so the farm defaults apply again -- and
  // re-issues them to the device, which is the whole point.
  clearDeviceSettings: (ieee: string) =>
    request<DeviceSettings>(`/zigbee/devices/${encodeURIComponent(ieee)}/settings`, { method: 'DELETE' }),
  adoptZigbeeSensor: (payload: {
    zigbee_ieee: string;
    name: string;
    location_id?: number | null;
    printer_id?: number | null;
    initial_binding?: ZigbeeSensorBindingInput;
  }) =>
    request<{ id: number; name: string }>('/zigbee/sensors', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  // Legacy target updates work for 0/1 binding only. For multiple targets use
  // the binding endpoints above; a scalar target update then returns 409.
  updateZigbeeSensor: (
    id: number,
    payload: { name?: string; location_id?: number | null; printer_id?: number | null },
  ) =>
    request<{ id: number; name: string }>(`/zigbee/sensors/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  // Unbind, NOT remove from the network: the device stays paired and keeps its
  // settings, so adopting it again restores what it had.
  deleteZigbeeSensor: (id: number) =>
    request<{ deleted: number }>(`/zigbee/sensors/${id}`, { method: 'DELETE' }),
  permitZigbeeJoin: (seconds: number) =>
    request<{ seconds: number }>('/zigbee/permit', {
      method: 'POST',
      body: JSON.stringify({ seconds }),
    }),
  removeZigbeeDevice: (ieee: string) =>
    request<{ removed: string; outcome: 'left' | 'forced'; deleted_plug_id: number | null }>(
      `/zigbee/devices/${encodeURIComponent(ieee)}`,
      { method: 'DELETE' },
    ),
  restartZigbeeCoordinator: () => request<ZigbeeStatus>('/zigbee/restart', { method: 'POST' }),
  // Reversible: stops the radio and clears the setting, keeping the network,
  // the paired devices and every plug row. Connect brings it all back.
  disconnectZigbeeCoordinator: () => request<ZigbeeStatus>('/zigbee/disconnect', { method: 'POST' }),
  // NOT reversible without a backup: erases the network key, so every plug has
  // to be re-paired by hand, at the plug. `plugs_kept` is how many rows are
  // waiting for those devices to come back.
  forgetZigbeeNetwork: () =>
    request<{ removed: string[]; plugs_kept: number; state: string }>('/zigbee/network', { method: 'DELETE' }),
  controlSmartPlug: (id: number, action: 'on' | 'off' | 'toggle') =>
    request<{ success: boolean; action: string }>(`/smart-plugs/${id}/control`, {
      method: 'POST',
      body: JSON.stringify({ action }),
    }),
  getSmartPlugStatus: (id: number) =>
    request<SmartPlugStatus>(`/smart-plugs/${id}/status`),
  getPlugPowerHistory: (plugId: number, hours: number) =>
    request<PlugPowerHistory>(`/smart-plugs/${plugId}/power-history?hours=${hours}`),
  getSensorHistory: (sensorId: number, kind: string, hours: number) =>
    request<SensorHistory>(`/zigbee/sensors/${sensorId}/history?kind=${encodeURIComponent(kind)}&hours=${hours}`),
  getSensorThresholds: (sensorId: number) =>
    request<{ thresholds: SensorThreshold[] }>(`/zigbee/sensors/${sensorId}/thresholds`),
  putSensorThresholds: (sensorId: number, thresholds: SensorThresholdInput[]) =>
    request<{ thresholds: SensorThreshold[] }>(`/zigbee/sensors/${sensorId}/thresholds`, {
      method: 'PUT',
      body: JSON.stringify({ thresholds }),
    }),
  getZigbeeBindingThresholds: (sensorId: number, bindingId: number) =>
    request<{ thresholds: BindingThreshold[] }>(`/zigbee/sensors/${sensorId}/bindings/${bindingId}/thresholds`),
  putZigbeeBindingThresholds: (sensorId: number, bindingId: number, thresholds: BindingThresholdInput[]) =>
    request<{ thresholds: BindingThreshold[] }>(`/zigbee/sensors/${sensorId}/bindings/${bindingId}/thresholds`, {
      method: 'PUT', body: JSON.stringify({ thresholds }),
    }),
  testSmartPlugConnection: (ip_address: string, username?: string | null, password?: string | null, plug_id?: number, secret_actions?: Record<string, 'keep' | 'clear' | 'replace'>) =>
    request<SmartPlugTestResult>('/smart-plugs/test-connection', {
      method: 'POST',
      body: JSON.stringify({ ip_address, username, password, plug_id, secret_actions }),
    }),

  // Tasmota Discovery (auto-detects network)
  startTasmotaScan: () =>
    request<TasmotaScanStatus>('/smart-plugs/discover/scan', { method: 'POST' }),
  getTasmotaScanStatus: () =>
    request<TasmotaScanStatus>('/smart-plugs/discover/status'),
  stopTasmotaScan: () =>
    request<TasmotaScanStatus>('/smart-plugs/discover/stop', { method: 'POST' }),
  getDiscoveredTasmotaDevices: () =>
    request<DiscoveredTasmotaDevice[]>('/smart-plugs/discover/devices'),

  // Home Assistant Integration
  testHAConnection: (url?: string, token?: string, secret_actions?: Record<string, SecretAction>) =>
    request<HATestConnectionResult>('/smart-plugs/ha/test-connection', {
      method: 'POST',
      body: JSON.stringify({ url, token, secret_actions }),
    }),
  getHAEntities: (search?: string) => {
    const params = search ? `?search=${encodeURIComponent(search)}` : '';
    return request<HAEntity[]>(`/smart-plugs/ha/entities${params}`);
  },
  getHASensorEntities: () =>
    request<HASensorEntity[]>('/smart-plugs/ha/sensors'),

  // Home Assistant sensors bound to a printer (#1148, #448)
  getHASensors: (printerId?: number) =>
    request<PrinterHASensor[]>(`/ha-sensors/${printerId ? `?printer_id=${printerId}` : ''}`),
  getHASensorReadings: (printerId: number) => haSensorReadingReads(printerId),
  getHASensorManagementReadings: () =>
    request<HASensorManagementBatch<PrinterHASensorManagementReading>>('/ha-sensors/management/readings'),
  getHASensorHistory: (sensorId: number, hours = 24) =>
    request<HASensorHistoryPoint[]>(`/ha-sensors/${sensorId}/history?hours=${hours}`),
  getBindableHAEntities: (search?: string) => {
    const params = search ? `?search=${encodeURIComponent(search)}` : '';
    return request<HADisplayEntity[]>(`/ha-sensors/entities${params}`);
  },
  createHASensor: (data: PrinterHASensorCreate) =>
    request<PrinterHASensor>('/ha-sensors/', { method: 'POST', body: JSON.stringify(data) }),
  updateHASensor: (id: number, data: PrinterHASensorUpdate) =>
    request<PrinterHASensor>(`/ha-sensors/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteHASensor: (id: number) =>
    request<{ message: string }>(`/ha-sensors/${id}`, { method: 'DELETE' }),

  getLocationHASensors: (locationId?: number) =>
    request<LocationHASensor[]>(`/location-ha-sensors/${locationId ? `?location_id=${locationId}` : ''}`),
  getLocationSensorPrimary: () => request<LocationSensorPrimary[]>('/location-ha-sensors/primary'),
  setLocationSensorPrimary: (data: LocationSensorPrimary) =>
    request<LocationSensorPrimary>('/location-ha-sensors/primary', { method: 'PUT', body: JSON.stringify(data) }),
  getLocationHASensorReadings: (locationId: number, showOnCard = true) =>
    request<LocationHASensorReading[]>(
      `/location-ha-sensors/by-location/${locationId}/readings?show_on_card=${showOnCard}`
    ),
  getLocationHASensorManagementReadings: () =>
    request<HASensorManagementBatch<LocationHASensorManagementReading>>('/location-ha-sensors/management/readings'),
  getLocationHASensorHistory: (sensorId: number, hours = 24) =>
    request<HASensorHistoryPoint[]>(`/location-ha-sensors/${sensorId}/history?hours=${hours}`),
  getBindableLocationHAEntities: (search?: string) => {
    const params = search ? `?search=${encodeURIComponent(search)}` : '';
    return request<HADisplayEntity[]>(`/location-ha-sensors/entities${params}`);
  },
  createLocationHASensor: (data: LocationHASensorCreate) =>
    request<LocationHASensor>('/location-ha-sensors/', { method: 'POST', body: JSON.stringify(data) }),
  updateLocationHASensor: (id: number, data: LocationHASensorUpdate) =>
    request<LocationHASensor>(`/location-ha-sensors/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteLocationHASensor: (id: number) =>
    request<{ message: string }>(`/location-ha-sensors/${id}`, { method: 'DELETE' }),

  // REST smart plug
  testRESTConnection: (url: string, method: string = 'GET', headers?: string | null) =>
    request<{ success: boolean; error: string | null }>('/smart-plugs/rest/test-connection', {
      method: 'POST',
      body: JSON.stringify({ url, method, headers }),
    }),
  testRESTDraft: (plug_id: number | undefined, draft: SmartPlugUpdate, endpoint: string = 'rest_on_url') =>
    request<{ success: boolean; error: string | null }>('/smart-plugs/rest/test-connection', {
      method: 'POST', body: JSON.stringify({ plug_id, draft, endpoint }),
    }),

  // Print Queue
  getQueue: (queueId?: number, status?: string, options?: { signal?: AbortSignal }) => {
    const params = new URLSearchParams();
    if (queueId) params.set('queue_id', String(queueId));
    if (status) params.set('status', status);
    return request<PrintQueueItem[]>(`/queue/?${params}`, { signal: options?.signal });
  },
  getQueueSummary: (options?: { signal?: AbortSignal }) =>
    request<QueueSummary>('/queue/summary', { signal: options?.signal }),
  getQueueIssues: (queueId: number, options?: { cursor?: number; limit?: number; signal?: AbortSignal }) => {
    const params = new URLSearchParams({ queue_id: String(queueId) });
    if (options?.cursor !== undefined) params.set('cursor', String(options.cursor));
    if (options?.limit !== undefined) params.set('limit', String(options.limit));
    return request<QueueIssuesPage>(`/queue/issues?${params}`, { signal: options?.signal });
  },
  getQueueItem: (id: number) => request<PrintQueueItem>(`/queue/${id}`),
  /**
   * The picture of a queued job's OWN captured bytes (m173, spec §4 / A09).
   *
   * ⚠️ **Fetched, not linked.** Unlike `getArchiveThumbnail` /
   * `getLibraryFileThumbnailUrl`, whose routes are deliberately public, this one
   * is behind the same `queue:read_all` / `queue:read_own` split as the queue
   * list itself — a picture is content, and a reader who cannot see the row may
   * not see its picture. An `<img src>` cannot carry a bearer token, and the
   * camera stream token beside it carries no identity, so it could not express
   * "their row, not yours". Hence the blob dance, the same one
   * `downloadProductExport` does for a permissioned file: the bytes are fetched
   * with the session's token and `useQueueRowPicture` hands `<img>` an object
   * URL. Ask only when the row's `source_thumbnail` is true.
   */
  getQueueItemSourceThumbnail: async (id: number): Promise<Blob> => {
    const headers: Record<string, string> = {};
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/queue/${id}/source-thumbnail`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new ApiError(formatErrorDetail(error.detail, response.status), response.status);
    }
    return response.blob();
  },
  addToQueue: (data: PrintQueueItemCreate) =>
    request<PrintQueueItem>('/queue/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** ``afterItemIds``: rows an earlier block of the same run created — the block goes behind
   *  the last of them still pending, so a multi-file «Run next» keeps its order (N03). */
  addNextQueueBlock: (items: PrintQueueItemCreate[], afterItemIds?: number[]) =>
    request<PrintQueueItem[]>('/queue/next-block', {
      method: 'POST',
      body: JSON.stringify(afterItemIds && afterItemIds.length > 0 ? { items, after_item_ids: afterItemIds } : { items }),
    }),
  getQueueCopySource: (itemId: number) => request<QueueCopySourceProfile>(`/queue/${itemId}/copy-source`),
  updateQueueItem: (id: number, data: PrintQueueItemUpdate) =>
    request<PrintQueueItem>(`/queue/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  removeFromQueue: (id: number) =>
    request<{ message: string }>(`/queue/${id}`, { method: 'DELETE' }),
  getStaggerState: () => request<StaggerState>('/queue/stagger-state'),
  getQueueForecast: (signal?: AbortSignal) => request<FarmForecast>('/queue/forecast', { signal }),
  getQueueTimeline: (hours: number, signal?: AbortSignal) =>
    request<QueueTimeline>(`/queue/timeline?hours=${hours}`, { signal }),
  // Queue item commands
  reorderQueueItem: (id: number, direction: 'up' | 'down') =>
    request<{ moved: number; direction: string; block_size: number }>(
      `/queue/${id}/reorder?direction=${direction}`,
      { method: 'POST' }
    ),
  bumpQueueItem: (id: number) =>
    request<{ shifted: number; block_size: number }>(`/queue/${id}/bump`, { method: 'POST' }),
  bumpQueueItemBottom: (id: number) =>
    request<{ shifted: number; block_size: number }>(`/queue/${id}/bump-bottom`, { method: 'POST' }),
  /** `keepOrder: false` clones without the source's order — an explicit choice (WS-13 E13 Q-02). */
  cloneQueueItem: (id: number, scope: 'single' | 'batch' = 'single', keepOrder = true) =>
    request<PrintQueueItem>(`/queue/${id}/clone?scope=${scope}${keepOrder ? '' : '&keep_order=false'}`, {
      method: 'POST',
    }),
  skipQueueItem: (id: number) =>
    request<{ status: string; item_id: number }>(`/queue/${id}/skip`, { method: 'POST' }),
  unskipQueueItem: (id: number) =>
    request<{ status: string; item_id: number }>(`/queue/${id}/unskip`, { method: 'POST' }),
  toggleManualStart: (id: number) =>
    request<{ manual_start: boolean; item_id: number }>(`/queue/${id}/manual-start`, { method: 'PATCH' }),
  retryQueueItem: (id: number) =>
    request<PrintQueueItem>(`/queue/${id}/retry`, { method: 'POST' }),
  bulkRetryQueueItems: (queueId: number, itemIds: number[], cancelledItemIds: number[] = []) =>
    request<{
      retried: number[];
      left_in_place: {
        id: number;
        reason: 'missing' | 'different_queue' | 'not_failed' | 'source_unavailable' | 'plate_answer_required';
      }[];
      not_attempted: number[];
    }>('/queue/bulk-retry', { method: 'POST', body: JSON.stringify({ queue_id: queueId, item_ids: itemIds,
      ...(cancelledItemIds.length ? { cancelled_item_ids: cancelledItemIds } : {}) }) }),
  // Batch operations
  groupItemsIntoBatch: (itemIds: number[]) =>
    request<{ batch_id: string; count: number }>(`/queue/batch`, {
      method: 'POST',
      body: JSON.stringify({ item_ids: itemIds }),
    }),
  // ⚠️ A batch action touches ONE printer queue — the one the operator acts in (G03 D1). AutoQueue
  // promotion gives the copies of one AutoQueue batch to several printers under the same `batch_id`,
  // so every call names its queue; without it the server refuses a batch that spans queues
  // (409 `batch_spans_queues`) rather than cancel or move another printer's work.
  ungroupBatch: (batchId: string, queueId: number) =>
    request<{ ungrouped: number; batch_id: string; queue_id: number }>(
      `/queue/batch/${batchId}/ungroup?queue_id=${queueId}`,
      { method: 'POST' },
    ),
  /** `batch_id` / `queue_id` are absent when nothing was pending there (`{cancelled: 0}`). */
  cancelBatch: (batchId: string, queueId: number) =>
    request<{ cancelled: number; batch_id?: string; queue_id?: number }>(
      `/queue/batch/${batchId}/cancel?queue_id=${queueId}`,
      { method: 'POST' },
    ),
  skipBatch: (batchId: string, queueId: number) =>
    request<{ skipped: number; batch_id?: string; queue_id?: number }>(
      `/queue/batch/${batchId}/skip?queue_id=${queueId}`,
      { method: 'POST' },
    ),
  reorderBatch: (batchId: string, queueId: number, direction: 'up' | 'down') =>
    request<{ moved: number; direction: string; batch_size: number; queue_id: number }>(
      `/queue/batch/${batchId}/reorder?direction=${direction}&queue_id=${queueId}`,
      { method: 'POST' }
    ),
  bumpBatch: (batchId: string, queueId: number) =>
    request<{ shifted: number; batch_size: number; queue_id: number }>(
      `/queue/batch/${batchId}/bump?queue_id=${queueId}`,
      { method: 'POST' },
    ),
  bumpBatchBottom: (batchId: string, queueId: number) =>
    request<{ shifted: number; batch_size: number; queue_id: number }>(
      `/queue/batch/${batchId}/bump-bottom?queue_id=${queueId}`,
      { method: 'POST' },
    ),
  /** `queueId` names whose copies change; `data.queue_id` is still where they move to. */
  updateBatch: (batchId: string, queueId: number, data: PrintQueueItemUpdate) =>
    request<{ updated: number; batch_id: string; fields: string[]; queue_id: number }>(
      `/queue/batch/${batchId}?queue_id=${queueId}`,
      {
        method: 'PATCH',
        body: JSON.stringify(data),
      },
    ),
  cloneBatch: (batchId: string, queueId: number, scope: 'one' | 'batch' = 'batch', keepOrder = true) =>
    request<{
      cloned: number; scope: string; source_batch_id?: string; new_batch_id?: string; new_item_id?: number;
      queue_id: number;
    }>(
      `/queue/batch/${batchId}/clone?scope=${scope}&queue_id=${queueId}${keepOrder ? '' : '&keep_order=false'}`,
      { method: 'POST' }
    ),
  reorderQueue: (items: { id: number; position: number }[]) =>
    request<{ message: string }>('/queue/reorder', {
      method: 'POST',
      body: JSON.stringify({ items }),
    }),
  cancelQueueItem: (id: number) =>
    request<{ message: string }>(`/queue/${id}/cancel`, { method: 'POST' }),
  stopQueueItem: (id: number) =>
    request<{ message: string }>(`/queue/${id}/stop`, { method: 'POST' }),
  startQueueItem: (id: number) =>
    request<PrintQueueItem>(`/queue/${id}/start`, { method: 'POST' }),
  /** What the waiting queues need a person for, grouped by printer (upstream #3615, G02 N15). */
  getQueueTodo: () => request<QueueTodo>('/queue/todo'),
  /** End a job's preheat or heat soak and send it now (upstream #3839). 409 when it is not heating. */
  startQueueItemNow: (id: number) =>
    request<{ message: string }>(`/queue/${id}/start-now`, { method: 'POST' }),
  /** «Print anyway» past a short spool «Loaded filament first» holds the job for (G02 N12). 409 when it no longer waits for one. */
  printQueueItemAnyway: (id: number) =>
    request<{ message: string; item_id: number }>(`/queue/${id}/print-anyway`, { method: 'POST' }),
  bulkUpdateQueue: (data: PrintQueueBulkUpdate) =>
    request<PrintQueueBulkUpdateResponse>('/queue/bulk', {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  /** Delete the failed/cancelled rows the Issues section is showing — ids in, counts out. */
  bulkDeleteQueueItems: (itemIds: number[]) =>
    request<PrintQueueBulkDeleteResponse>('/queue/bulk-delete', {
      method: 'POST',
      body: JSON.stringify({ item_ids: itemIds }),
    }),

  // Auto Queue — single global router-queue above per-printer queues
  getAutoQueue: (status?: 'pending' | 'assigned' | 'cancelled' | 'failed' | 'pending,failed', batchId?: string, options?: { signal?: AbortSignal }) => {
    const params = new URLSearchParams();
    if (status) params.set('status', status);
    if (batchId) params.set('batch_id', batchId);
    const qs = params.toString();
    return request<AutoQueueItem[]>(`/auto-queue/${qs ? `?${qs}` : ''}`, { signal: options?.signal });
  },
  previewAutoQueueRouting: (data: { archive_id?: number; library_file_id?: number; plate_ids: number[];
    target_model?: string | null; target_location_id?: number | null; feed_policy?: FeedPolicy; force_color_match: boolean;
    allow_base_material_match: boolean;
    filament_overrides?: AutoQueueFilamentOverride[] }) =>
    request<RoutingPreview>('/auto-queue/routing-preview', { method: 'POST', body: JSON.stringify(data) }),
  previewPrinterRouting: (data: { archive_id?: number; library_file_id?: number; source_queue_item_id?: number; editing_queue_item?: boolean;
    targets: PrinterRoutingTarget[]; feed_policy?: FeedPolicy; force_color_match: boolean;
    allow_base_material_match: boolean; filament_overrides?: AutoQueueFilamentOverride[] }) =>
    request<PrinterRoutingPreview>('/auto-queue/printer-routing-preview', { method: 'POST', body: JSON.stringify(data) }),
  getAutoQueueStats: (signal?: AbortSignal) => request<AutoQueueStats>('/auto-queue/stats', { signal }),
  getAutoQueuePendingSummary: (options?: { signal?: AbortSignal }) =>
    request<AutoQueuePendingSummary>('/auto-queue/summary', { signal: options?.signal }),
  getAutoQueueItem: (id: number) => request<AutoQueueItem>(`/auto-queue/${id}`),
  addToAutoQueue: (data: AutoQueueItemCreate) =>
    request<AutoQueueItem>('/auto-queue/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateAutoQueueItem: (id: number, data: AutoQueueItemUpdate) =>
    request<AutoQueueItem>(`/auto-queue/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  removeFromAutoQueue: (id: number) =>
    request<AutoQueueItem>(`/auto-queue/${id}`, { method: 'DELETE' }),
  reorderAutoQueue: (items: { id: number; position: number }[]) =>
    request<{ reordered: number }>('/auto-queue/reorder', {
      method: 'POST',
      body: JSON.stringify({ items }),
    }),
  assignAutoQueueNow: (id: number) =>
    request<AutoQueueItem>(`/auto-queue/${id}/assign-now`, { method: 'POST' }),
  retryAutoQueue: (id: number) =>
    request<AutoQueueItem>(`/auto-queue/${id}/retry`, { method: 'POST' }),
  /** A waiting AutoQueue job's copy, last in the AutoQueue; `keepOrder: false` as for a printer-queue clone. */
  cloneAutoQueueItem: (id: number, keepOrder = true) =>
    request<AutoQueueItem>(`/auto-queue/${id}/clone${keepOrder ? '' : '?keep_order=false'}`, { method: 'POST' }),
  /**
   * Rebalance the named rows across printer models (spec 2026-09-10).
   *
   * ⚠️ **Chunked by 64, because the endpoint refuses more** (`item_ids` is
   * `1..64` on `AutoQueueRebalanceRequest`). The `×N` action sends every copy of
   * a collapsed run, and a run of 150 — the scenario the feature was built for —
   * would come back as a raw 422 toast. The chunks go one at a time: each one
   * moves rows and consumes idle capacity the next one must see.
   */
  rebalanceAutoQueueItems: async (itemIds: number[]): Promise<RebalanceResult> => {
    const chunks: number[][] = [];
    for (let i = 0; i < itemIds.length; i += REBALANCE_CHUNK) chunks.push(itemIds.slice(i, i + REBALANCE_CHUNK));
    // An empty selection still asks, and the server still refuses it — the
    // chunking must not turn a caller's mistake into a silent success.
    if (chunks.length === 0) chunks.push([]);
    const merged: RebalanceResult = { converted: 0, created: 0, cancelled: 0, moved_parts: 0, skipped: [] };
    for (const chunk of chunks) {
      const page = await request<RebalanceResult>('/auto-queue/rebalance', {
        method: 'POST',
        body: JSON.stringify({ item_ids: chunk }),
      });
      merged.converted += page.converted;
      merged.created += page.created;
      merged.cancelled += page.cancelled;
      merged.moved_parts += page.moved_parts;
      merged.skipped.push(...page.skipped);
    }
    return merged;
  },
  // One edit for every still-pending copy of a batch (position excluded
  // server-side so a group edit cannot undo a manual reorder).
  updateAutoQueueBatch: (batchId: string, data: AutoQueueItemUpdate) =>
    request<{ affected: number; batch_id: string }>(`/auto-queue/batch/${batchId}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  cancelAutoQueueBatch: (batchId: string) =>
    request<{ affected: number; batch_id: string }>(`/auto-queue/batch/${batchId}`, {
      method: 'DELETE',
    }),

  // Printer Queues (queue-level operations)
  previewQueueAutoTransfer: (id: number) => request<QueueAutoTransferPreview>(`/queue/${id}/auto-transfer-preview`),
  moveQueueToAuto: (id: number, data: QueueAutoTransferApply) =>
    request<{ old_item_id: number; resulting_auto_item_id: number; mode: 'rearmed' | 'created' }>(`/queue/${id}/move-to-auto`, { method: 'POST', body: JSON.stringify(data) }),
  getQueueStatusSummary: (options?: { signal?: AbortSignal }) =>
    request<QueueStatusSummary>('/queues/status-summary', { signal: options?.signal }),
  getQueues: (options?: { signal?: AbortSignal }) =>
    request<PrinterQueue[]>('/queues/', { signal: options?.signal }),
  updateQueue: (queueId: number, data: { status?: 'idle' | 'paused'; is_paused?: boolean; auto_distribute_eligible?: boolean }) =>
    request<PrinterQueue>(`/queues/${queueId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  /**
   * The operator has dealt with the printer's last failure: «only after a successful previous
   * print» passes again. `acknowledged: false` — no failure was holding anything. When an older
   * failure is the newest finished row afterwards, `previous_print_failed` stays set.
   */
  acknowledgeQueueFailure: (queueId: number) =>
    request<{ acknowledged: boolean }>(`/queues/${queueId}/acknowledge-failure`, { method: 'POST' }),

  // K-Profiles
  getKProfiles: (printerId: number, nozzleDiameter = '0.4') =>
    request<KProfilesResponse>(`/printers/${printerId}/kprofiles/?nozzle_diameter=${nozzleDiameter}`),
  // `confirmed: false` = sent, and the printer never answered. Not a failure
  // (silence is not a refusal), but not something to call "saved" either.
  setKProfile: (printerId: number, profile: KProfileCreate) =>
    request<{ success: boolean; message: string; confirmed?: boolean }>(`/printers/${printerId}/kprofiles/`, {
      method: 'POST',
      body: JSON.stringify(profile),
    }),
  deleteKProfile: (printerId: number, profile: KProfileDelete) =>
    request<{ success: boolean; message: string; confirmed?: boolean }>(`/printers/${printerId}/kprofiles/`, {
      method: 'DELETE',
      body: JSON.stringify(profile),
    }),
  setKProfilesBatch: (printerId: number, profiles: KProfileCreate[]) =>
    request<{ success: boolean; message: string; confirmed?: boolean }>(`/printers/${printerId}/kprofiles/batch`, {
      method: 'POST',
      body: JSON.stringify(profiles),
    }),

  // K-Profile Notes — keyed by stable filament_calibration_id since m065.
  // `settingId` is accepted as a hint when caller doesn't have the fc_id;
  // backend resolves via the printer's live K-profile list.
  getKProfileNotes: (printerId: number) =>
    request<KProfileNotesResponse>(`/printers/${printerId}/kprofiles/notes`),
  setKProfileNote: (
    printerId: number,
    payload: { filament_calibration_id?: number; setting_id?: string; note: string },
  ) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/kprofiles/notes`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  deleteKProfileNote: (printerId: number, filamentCalibrationId: number) =>
    request<{ success: boolean; message: string }>(`/printers/${printerId}/kprofiles/notes/${filamentCalibrationId}`, {
      method: 'DELETE',
    }),

  // Slot Preset Mappings

  // AMS Labels (user-defined friendly names)
  getAmsLabels: (printerId: number) => amsLabelReads(printerId),
  /** The printer's newest archive, or null when it has none the caller may see. */
  getLastPrint: (printerId: number) => lastPrintReads(printerId),
  saveAmsLabel: (printerId: number, amsId: number, label: string, amsSerial = '') =>
    request<{ ams_id: number; label: string }>(
      `/printers/${printerId}/ams-labels/${amsId}`,
      {
        method: 'PUT',
        body: JSON.stringify({ label, ams_serial: amsSerial }),
      }
    ),
  deleteAmsLabel: (printerId: number, amsId: number, amsSerial = '') =>
    request<{ success: boolean }>(`/printers/${printerId}/ams-labels/${amsId}?ams_serial=${encodeURIComponent(amsSerial)}`, {
      method: 'DELETE',
    }),

  // External input names and links (upstream #3874), keyed by the stored index 0..8
  getExternalInputs: (printerId: number) => externalInputReads(printerId),
  /** An empty name and link clear the input back to its default label. */
  saveExternalInput: (printerId: number, extIndex: number, body: ExternalInputSetting) =>
    request<ExternalInputSetting>(`/printers/${printerId}/external-inputs/${extIndex}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  configureAmsSlot: (
    printerId: number,
    amsId: number,
    trayId: number,
    config: {
      tray_info_idx: string;
      tray_type: string;
      tray_sub_brands: string;
      tray_color: string;
      nozzle_temp_min: number;
      nozzle_temp_max: number;
      cali_idx: number;
      nozzle_diameter: string;
      setting_id?: string;
      kprofile_filament_id?: string;
      kprofile_setting_id?: string;
      k_value?: number;
    }
  ) => {
    const params = new URLSearchParams({
      tray_info_idx: config.tray_info_idx,
      tray_type: config.tray_type,
      tray_sub_brands: config.tray_sub_brands,
      tray_color: config.tray_color,
      nozzle_temp_min: config.nozzle_temp_min.toString(),
      nozzle_temp_max: config.nozzle_temp_max.toString(),
      cali_idx: config.cali_idx.toString(),
      nozzle_diameter: config.nozzle_diameter,
    });
    if (config.setting_id) {
      params.set('setting_id', config.setting_id);
    }
    if (config.kprofile_filament_id) {
      params.set('kprofile_filament_id', config.kprofile_filament_id);
    }
    if (config.kprofile_setting_id) {
      params.set('kprofile_setting_id', config.kprofile_setting_id);
    }
    if (config.k_value !== undefined && config.k_value > 0) {
      params.set('k_value', config.k_value.toString());
    }
    // `warnings`: codes of what did NOT reach the printer (the dialog words them).
    return request<{ success: boolean; message: string; warnings?: string[] }>(
      `/printers/${printerId}/slots/${amsId}/${trayId}/configure?${params}`,
      { method: 'POST' }
    );
  },
  resetAmsSlot: (printerId: number, amsId: number, trayId: number) =>
    request<{ success: boolean; message: string }>(
      `/printers/${printerId}/ams/${amsId}/tray/${trayId}/reset`,
      { method: 'POST' }
    ),


  // Notification Providers
  getNotificationProviders: () => request<NotificationProvider[]>('/notifications/'),
  getNotificationEvents: () => request<ProviderEventInfo[]>('/notifications/events'),
  getNotificationProvider: (id: number) => request<NotificationProvider>(`/notifications/${id}`),
  createNotificationProvider: (data: NotificationProviderCreate) =>
    request<NotificationProvider>('/notifications/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateNotificationProvider: (id: number, data: NotificationProviderUpdate) =>
    request<NotificationProvider>(`/notifications/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteNotificationProvider: (id: number) =>
    request<{ message: string }>(`/notifications/${id}`, { method: 'DELETE' }),
  testNotificationProvider: (id: number) =>
    request<NotificationTestResponse>(`/notifications/${id}/test`, { method: 'POST' }),
  testNotificationConfig: (data: NotificationTestRequest) =>
    request<NotificationTestResponse>(data.provider_id ? `/notifications/${data.provider_id}/test-config` : '/notifications/test-config', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  testAllNotificationProviders: () =>
    request<{
      tested: number;
      success: number;
      failed: number;
      results: Array<{
        provider_id: number;
        provider_name: string;
        provider_type: string;
        success: boolean;
        message: string;
      }>;
    }>('/notifications/test-all', { method: 'POST' }),

  // Notification Templates
  getNotificationTemplates: () => request<NotificationTemplate[]>('/notification-templates'),
  getNotificationTemplate: (id: number) => request<NotificationTemplate>(`/notification-templates/${id}`),
  updateNotificationTemplate: (id: number, data: NotificationTemplateUpdate) =>
    request<NotificationTemplate>(`/notification-templates/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  resetNotificationTemplate: (id: number) =>
    request<NotificationTemplate>(`/notification-templates/${id}/reset`, {
      method: 'POST',
    }),
  getTemplateVariables: () => request<EventVariablesResponse[]>('/notification-templates/variables'),
  previewTemplate: (data: TemplatePreviewRequest) =>
    request<TemplatePreviewResponse>('/notification-templates/preview', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  // Notification Logs
  getNotificationLogs: (params?: {
    limit?: number;
    offset?: number;
    provider_id?: number;
    event_type?: string;
    success?: boolean;
    days?: number;
  }) => {
    const searchParams = new URLSearchParams();
    if (params?.limit) searchParams.set('limit', String(params.limit));
    if (params?.offset) searchParams.set('offset', String(params.offset));
    if (params?.provider_id) searchParams.set('provider_id', String(params.provider_id));
    if (params?.event_type) searchParams.set('event_type', params.event_type);
    if (params?.success !== undefined) searchParams.set('success', String(params.success));
    if (params?.days) searchParams.set('days', String(params.days));
    return request<NotificationLogEntry[]>(`/notifications/logs?${searchParams}`);
  },
  getNotificationLogStats: (days = 7) =>
    request<NotificationLogStats>(`/notifications/logs/stats?days=${days}`),
  clearNotificationLogs: (olderThanDays = 30) =>
    request<{ deleted: number; message: string }>(
      `/notifications/logs?older_than_days=${olderThanDays}`,
      { method: 'DELETE' }
    ),

  // Spoolman Integration
  getSpoolmanStatus: () => request<SpoolmanStatus>('/spoolman/status'),
  migrateSpoolmanTags: (dryRun: boolean) =>
    request<SpoolmanTagMigrationReport>(`/spoolman/inventory/tags/migrate?dry_run=${dryRun}`, {
      method: 'POST',
    }),
  getSpoolmanSizeMismatches: () => request<SpoolmanSizeMismatch[]>('/spoolman/inventory/spools/size-mismatches'),
  applyFilamentSizeToSpoolmanSpool: (spoolId: number) =>
    request<{ id: number; initial_weight: number | null; remaining_weight: number | null }>(
      `/spoolman/inventory/spools/${spoolId}/use-filament-size`,
      { method: 'POST' },
    ),
  connectSpoolman: () =>
    request<{ success: boolean; message: string }>('/spoolman/connect', {
      method: 'POST',
    }),
  disconnectSpoolman: () =>
    request<{ success: boolean; message: string }>('/spoolman/disconnect', {
      method: 'POST',
    }),
  syncPrinterAms: (printerId: number) =>
    request<SpoolmanSyncResult>(`/spoolman/sync/${printerId}`, {
      method: 'POST',
    }),
  syncAllPrintersAms: () =>
    request<SpoolmanSyncResult>('/spoolman/sync-all', {
      method: 'POST',
    }),
  getSpoolmanSpools: () =>
    request<{ spools: unknown[] }>('/spoolman/spools'),
  getSpoolmanFilaments: () =>
    request<{ filaments: unknown[] }>('/spoolman/filaments'),
  getUnlinkedSpools: () =>
    request<UnlinkedSpool[]>('/spoolman/spools/unlinked'),
  getLinkedSpools: () =>
    request<LinkedSpoolsMap>('/spoolman/spools/linked'),
  linkSpool: (
    spoolId: number,
    context: {
      spoolTag: string;
      printerId: number;
      amsId: number;
      trayId: number;
    }
  ) =>
    request<{ success: boolean; message: string }>(`/spoolman/spools/${spoolId}/link`, {
      method: 'POST',
      body: JSON.stringify({
        spool_tag: context.spoolTag,
        printer_id: context.printerId,
        ams_id: context.amsId,
        tray_id: context.trayId,
      }),
    }),
  unlinkSpool: (spoolId: number) =>
    request<{ success: boolean; message: string }>(`/spoolman/spools/${spoolId}/unlink`, {
      method: 'POST',
    }),
  createSpoolmanSpoolFromSlot: (data: { printer_id: number; ams_id: number; tray_id: number }) =>
    request<{ success: boolean; spool_id: number | null }>(`/spoolman/spools/from-slot`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // tag_uid / tray_uuid: the tag the person was shown; another one in the slot now is a 409 (upstream #3658).
  createSpoolFromSlot: (data: { printer_id: number; ams_id: number; tray_id: number; tag_uid?: string; tray_uuid?: string }) =>
    request<InventorySpool>(`/inventory/spools/from-slot`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getSpoolmanSettings: () =>
    request<{ spoolman_enabled: string; spoolman_url: string; spoolman_sync_mode: string; spoolman_disable_weight_sync: string; spoolman_report_partial_usage: string; auto_add_unknown_rfid: string; }>('/settings/spoolman'),
  // What switching the inventory mode would take away — the switch clears every
  // slot assignment of the mode being left, so the settings page asks with this.
  getSpoolmanModeSwitchPreview: (enable: boolean) =>
    request<{ assignments: number; printing: string[] }>(
      `/settings/spoolman/mode-switch-preview?enable=${enable ? 'true' : 'false'}`,
    ),
  // What saving this Spoolman address would take away — a new address is another
  // Spoolman database, so the save removes every slot binding and K link.
  getSpoolmanAddressChangePreview: (url: string) =>
    request<{
      base_change: boolean;
      slot_bindings: number;
      k_links: number;
      threedfp_links: number;
      blocked: boolean;
      printing: string[];
    }>(
      `/settings/spoolman/address-change-preview?url=${encodeURIComponent(url)}`,
    ),
  updateSpoolmanSettings: (data: { spoolman_enabled?: string; spoolman_url?: string; spoolman_sync_mode?: string; spoolman_disable_weight_sync?: string; spoolman_report_partial_usage?: string; auto_add_unknown_rfid?: string; }) =>
    request<{ spoolman_enabled: string; spoolman_url: string; spoolman_sync_mode: string; spoolman_disable_weight_sync: string; spoolman_report_partial_usage: string; auto_add_unknown_rfid: string; }>('/settings/spoolman', {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  // Spool labels (B.1) — PDF rendered server-side, returned as Blob.
  // ``display_name`` is the per-spool override for the label's bold central
  // line; the modal forwards what ``formatSpoolDisplayName`` produced from
  // the user's spool_display_template setting so the label matches the UI.
  printSpoolLabels: async (body: SpoolLabelRequest): Promise<Blob> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/inventory/labels`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.blob();
  },
  printSpoolmanSpoolLabels: async (body: SpoolLabelRequest): Promise<Blob> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/spoolman/labels`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.blob();
  },
  /**
   * The same selection as pictures instead of a PDF.
   *
   * ⚠️ The picture is the DESIGN at its own size: paper is a fact about a PDF,
   * so no sheet travels here. Drawn by the server from the renderer that
   * prints — the dialog's preview is this call with one spool.
   */
  renderSpoolLabelPictures: async (
    body: SpoolLabelRequest & { dpi: LabelPictureDpi },
    spoolman: boolean,
    signal?: AbortSignal,
  ): Promise<LabelPictures> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/${spoolman ? 'spoolman' : 'inventory'}/labels/png`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const raw = response.headers.get('X-Label-Warnings');
    return {
      blob: await response.blob(),
      filename: parseContentDispositionFilename(response.headers.get('Content-Disposition')),
      warnings: parseLabelWarnings(raw),
    };
  },

  // ── Label templates ──────────────────────────────────────────────────
  // ⚠️ getLabelTemplates stays PARAMETER-FREE — an optional argument breaks
  // TanStack's `queryFn: api.getLabelTemplates` inference.
  getLabelTemplates: () => request<LabelTemplate[]>('/label-templates'),
  getLabelTemplate: (id: number) => request<LabelTemplate>(`/label-templates/${id}`),
  createLabelTemplate: (body: LabelTemplateInput) =>
    request<LabelTemplate>('/label-templates', { method: 'POST', body: JSON.stringify(body) }),
  updateLabelTemplate: (id: number, body: LabelTemplateInput) =>
    request<LabelTemplate>(`/label-templates/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  duplicateLabelTemplate: (id: number) =>
    request<LabelTemplate>(`/label-templates/${id}/duplicate`, { method: 'POST' }),
  deleteLabelTemplate: (id: number) =>
    request<void>(`/label-templates/${id}`, { method: 'DELETE' }),
  // ⚠️ The subject is REQUIRED: called as a bare `queryFn` TanStack would hand it the query context.
  getLabelPlaceholders: (subject: LabelSubject) =>
    request<LabelPlaceholder[]>(`/label-templates/placeholders?subject=${subject}`),
  getLabelSheets: () => request<LabelSheet[]>('/label-templates/sheets'),
  createLabelSheet: (body: LabelSheetInput) =>
    request<LabelSheet>('/label-templates/sheets', { method: 'POST', body: JSON.stringify(body) }),
  updateLabelSheet: (id: number, body: LabelSheetInput) =>
    request<LabelSheet>(`/label-templates/sheets/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  duplicateLabelSheet: (id: number) =>
    request<LabelSheet>(`/label-templates/sheets/${id}/duplicate`, { method: 'POST' }),
  deleteLabelSheet: (id: number) =>
    request<void>(`/label-templates/sheets/${id}`, { method: 'DELETE' }),
  /**
   * What is wrong with a sheet that is still being typed — every problem at
   * once, in the system's language, with nothing saved or drawn.
   *
   * ⚠️ The editor asks instead of computing: the paper table, the slack and the
   * bounds live on the server, and a second copy here is how the editor and the
   * save would stop agreeing.
   */
  checkLabelSheet: (body: LabelSheetInput) =>
    request<{ problems: string[] }>('/label-templates/sheets/check', { method: 'POST', body: JSON.stringify(body) }),

  /**
   * The whole page, with a design laid into every cell.
   *
   * ⚠️ The geometry travels in the body and the design by id — the geometry is
   * what you are editing, the design is what you are checking it against. Comes
   * back as a PDF, because a page is what a PDF is for.
   */
  previewLabelSheet: async (body: { sheet: LabelSheetInput; template_id: number }): Promise<LabelPreview> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/label-templates/sheets/preview`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const raw = response.headers.get('X-Label-Warnings');
    return {
      blob: await response.blob(),
      warnings: parseLabelWarnings(raw),
    };
  },

  /**
   * Render a design that has not been saved.
   *
   * ⚠️ The template travels in the BODY, not by id: dragging a box must not
   * have to save anything, and the picture has to come from the renderer that
   * will do the printing. Raw fetch because the answer is a PNG — `request<T>`
   * is for JSON — and because the warnings ride in a header beside it.
   */
  previewLabelTemplate: async (body: {
    template: LabelTemplateInput;
    spool_id?: number | null;
    dots_per_mm?: number;
    /** The picture a driver makes (the PDF, in colour) instead of a thermal
     *  head's one-bit raster. */
    colour?: boolean;
  }): Promise<LabelPreview> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/label-templates/preview`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const raw = response.headers.get('X-Label-Warnings');
    return {
      blob: await response.blob(),
      warnings: parseLabelWarnings(raw),
    };
  },

  /**
   * Print the design on screen, with example data, on a real printer.
   *
   * ⚠️ Unsaved, like the preview — checking a design before committing to it
   * means before saving it. Goes through the same gate, renderer and queue a
   * real print does, so a test that succeeds says something about the print it
   * rehearses.
   */
  testPrintLabelTemplate: (body: { device_id: number; template: LabelTemplateInput }) =>
    request<{ job_id: number; warnings: string[] }>('/label-templates/test-print', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // ── Direct-to-device label printing ─────────────────────────────────
  // ⚠️ getLabelDevices stays PARAMETER-FREE. An optional argument breaks
  // TanStack's `queryFn: api.getLabelDevices` inference — the same trap
  // getPrinters / getPrintersWithArchived already exists to avoid.
  getLabelDevices: () => request<LabelDevice[]>('/label-devices'),
  updateLabelDevice: (id: number, body: LabelDeviceUpdate) =>
    request<LabelDevice>(`/label-devices/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  deleteLabelDevice: (id: number) =>
    request<void>(`/label-devices/${id}`, { method: 'DELETE' }),
  getLabelNetworkOptions: () => request<LabelNetworkOptions>('/label-devices/network-options'),
  createNetworkLabelDevice: (body: LabelNetworkDeviceCreate) =>
    request<LabelDevice>('/label-devices/network', { method: 'POST', body: JSON.stringify(body) }),
  testLabelDevice: (id: number) => request<LabelJob>(`/label-devices/${id}/test`, { method: 'POST' }),
  getLabelJobs: (deviceId?: number) =>
    request<LabelJob[]>(deviceId ? `/label-jobs?device_id=${deviceId}` : '/label-jobs'),
  createLabelJobs: (body: LabelJobCreate) =>
    request<LabelJob[]>('/label-jobs', { method: 'POST', body: JSON.stringify(body) }),
  cancelLabelJob: (id: number) => request<void>(`/label-jobs/${id}`, { method: 'DELETE' }),
  getLabelCassettes: () => request<LabelCassette[]>('/label-cassettes'),
  putLabelCassette: (barcode: string, body: { width_mm: number; height_mm: number; name?: string | null }) =>
    request<LabelCassette>(`/label-cassettes/${encodeURIComponent(barcode)}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  forgetLabelCassette: (barcode: string) =>
    request<void>(`/label-cassettes/${encodeURIComponent(barcode)}`, { method: 'DELETE' }),
  // Binary, so raw fetch — request<T> is for JSON. Same picture the device
  // would get, at the device's own resolution.
  previewDeviceLabel: async (
    body: { device_id: number; spool: SpoolLabelEntry; template_id?: number },
    signal?: AbortSignal,
  ): Promise<Blob> => {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/label-jobs/preview`, {
      method: 'POST',
      headers,
      body: JSON.stringify(body),
      signal,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.blob();
  },

  // ── Order labels (G04 · N30) ──────────────────────────────────────────
  // Binary answers through postForFile: it sends the time zone (the last print is
  // dated in the reader's day) and the language a refusal comes back in.
  printOrderLabels: async (body: OrderLabelRequest): Promise<Blob> =>
    (await postForFile('/order-labels', body)).blob(),
  renderOrderLabelPictures: async (
    body: OrderLabelRequest & { dpi: LabelPictureDpi },
    signal?: AbortSignal,
  ): Promise<LabelPictures> => {
    const response = await postForFile('/order-labels/png', body, signal);
    return {
      blob: await response.blob(),
      filename: parseContentDispositionFilename(response.headers.get('Content-Disposition')),
      warnings: parseLabelWarnings(response.headers.get('X-Label-Warnings')),
    };
  },
  createOrderLabelJobs: (body: { device_id: number; orders: OrderLabelEntry[]; template_id?: number; copies?: number }) =>
    request<LabelJob[]>('/order-labels/jobs', { method: 'POST', body: JSON.stringify(body) }),
  previewOrderDeviceLabel: async (
    body: { device_id: number; order: OrderLabelEntry; template_id?: number },
    signal?: AbortSignal,
  ): Promise<Blob> => (await postForFile('/order-labels/jobs/preview', body, signal)).blob(),

  // Filament family catalog (spec A)
  getFilamentFamilies: (q = '', limit = 200) =>
    request<FilamentFamily[]>(`/filament-families?q=${encodeURIComponent(q)}&limit=${limit}`),
  getFilamentFamilyCatalogColors: (filamentId: string) =>
    request<ColorCatalogEntry[]>(`/inventory/colors/family?filament_family_id=${encodeURIComponent(filamentId)}`),
  getFilamentFamilyPresets: (filamentId: string, printerName = '') =>
    request<FamilyPresetInfo[]>(
      `/filament-families/${encodeURIComponent(filamentId)}/presets?printer_name=${encodeURIComponent(printerName)}`,
    ),
  triggerFilamentPresetSync: () => request<{ queued: boolean }>(`/filament-families/sync`, { method: 'POST' }),
  // Authoring (spec B)
  getFilamentAuthoringOptions: () => request<AuthoringOptions>(`/filament-families/authoring-options`),
  createFilamentFamily: (data: CreateFamilyRequest) =>
    request<CreateFamilyResponse>(`/filament-families`, { method: 'POST', body: JSON.stringify(data) }),
  deleteFilamentFamily: (filamentId: string, alsoCloud = false) =>
    request<{ presets_deleted: number; cloud_deleted: number }>(
      `/filament-families/${encodeURIComponent(filamentId)}?also_cloud=${alsoCloud}`,
      { method: 'DELETE' },
    ),
  pushFilamentFamily: (filamentId: string, ecosystem: 'bambu' | 'orca' = 'bambu') =>
    request<{ results: FamilyPushResult[] }>(
      `/filament-families/${encodeURIComponent(filamentId)}/push?ecosystem=${ecosystem}`,
      { method: 'POST' },
    ),
  resolvePushFamilyConflict: (filamentId: string, presetRowId: number, action: 'force' | 'adopt') =>
    request<{ status: string; profile_id: string | null }>(
      `/filament-families/${encodeURIComponent(filamentId)}/push-resolve`,
      { method: 'POST', body: JSON.stringify({ preset_row_id: presetRowId, action }) },
    ),
  getAuthoredFamilies: () => request<{ families: AuthoredFamily[] }>('/filament-families/authored'),

  // Inventory
  // ⚠️ LEGACY flat list — signature and shape pinned (task 4, 2026-08-29
  // server-driven-lists). Never send `page` from here: `page` flips the
  // endpoint to the `{items, meta}` envelope. Keep the legacy response for
  // existing clients; local UI helpers use bounded projections below.
  // InventoryPage itself now rides the paged fns below.
  getSpools: (includeArchived = false) =>
    request<InventorySpool[]>(`/inventory/spools?include_archived=${includeArchived}`),
  getAutoStockSpoolGroups: () =>
    request<(StockSpoolGroup & { available_count: number })[]>('/inventory/spools/auto-stock-groups'),
  // Server-driven variants (task 4) — the ONLY callers allowed to set `page`.
  getSpoolsPaged: (params: SpoolListParams = {}) =>
    request<SpoolListPage>(`/inventory/spools?${spoolListSearchParams(params)}`),
  getSpoolGroupsPaged: (params: SpoolListParams = {}) => {
    const qs = spoolListSearchParams(params);
    qs.set('group_similar', 'true');
    return request<SpoolGroupPage>(`/inventory/spools?${qs}`);
  },
  /** Every id matching the filters — the explicit "Select all N matching"
   *  feed (task 2). The caller materializes the answer into a selection id
   *  set; bulk actions stay selection-scoped, never filter-scoped. 400 over
   *  the server's sanity cap (50 000). */
  getSpoolIds: (params: SpoolListParams = {}) =>
    request<{ ids: number[] }>(`/inventory/spools/ids?${spoolFilterSearchParams(params)}`),
  /** Distinct dropdown values under one archived tab (task 2). */
  getSpoolFacets: (archived?: 'active' | 'archived') =>
    request<SpoolFacets>(`/inventory/spools/facets${archived ? `?archived=${archived}` : ''}`),
  /**
   * The nozzle temperature range of the filament `slicerFilament` names (upstream #3769):
   * its family's, when all of the family's presets agree on one. All fields are null when
   * the filament is unknown, states no range or its presets disagree; nothing is stored.
   */
  getPresetNozzleRange: (slicerFilament: string) =>
    request<PresetNozzleRange>(
      `/inventory/preset-nozzle-range?${new URLSearchParams({ slicer_filament: slicerFilament })}`,
    ),
  getSpoolFamilyColors: (filamentFamilyId: string) =>
    request<{ hex_color: string; color_name: string }[]>(
      `/inventory/spools/family-colors?filament_family_id=${encodeURIComponent(filamentFamilyId)}`,
    ),
  getSpoolPicker: (params: {
    printer_id: number; ams_id: number; tray_id: number;
    tray_material?: string; tray_profile?: string; q?: string;
    show_all?: boolean; replacing_spool_id?: number; page: number;
  }, signal?: AbortSignal) => {
    const query = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== '') query.set(key, String(value));
    });
    return request<SpoolPickerPage>(`/inventory/spools/picker?${query}`, { signal });
  },
  /** The stats bar, aggregated server-side (task 5). Farm-wide and
   *  unfiltered — the memo it replaced read the whole feed, not the filter. */
  getInventoryStats: () => request<InventoryStats>('/inventory/stats'),
  getStockByColor: () => request<InventoryColorStat[]>('/inventory/stats/by-color'),
  getSpool: (id: number, labelKey?: string) =>
    request<InventorySpool>(`/inventory/spools/${id}${labelKey ? `?label_key=${encodeURIComponent(labelKey)}` : ''}`),
  // ── CSV import/export (#1576) ────────────────────────────────────────────
  // dry_run=true → preview (no write); omitted → real import. Both share one
  // multipart upload helper; see `uploadSpoolsCsv` above.
  importSpoolsCsvPreview: (file: File, options?: CsvImportOptions): Promise<CsvImportPreview> =>
    uploadSpoolsCsv<CsvImportPreview>(file, true, options),
  importSpoolsCsv: (file: File, options?: CsvImportOptions): Promise<CsvImportResult> =>
    uploadSpoolsCsv<CsvImportResult>(file, false, options),
  // Every spool matching the current filters, not the table's page: the ids
  // endpoint's builder keeps every list filter and drops paging and sort.
  createSpoolExportLink: (filters: SpoolListParams, options: TableExportOptions) =>
    request<ExportLink>('/inventory/spools/export/link', {
      method: 'POST',
      body: JSON.stringify({
        ...searchParamsBody(spoolFilterSearchParams(filters), ['colors', 'color_rgbas']),
        ...options,
      }),
    }),
  createSpool: (data: Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>) =>
    request<InventorySpool>('/inventory/spools', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  bulkCreateSpools: (
    data: Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>,
    quantity: number,
    autoIncrementLot = false,
  ) =>
    request<InventorySpool[]>('/inventory/spools/bulk', {
      method: 'POST',
      body: JSON.stringify({ spool: data, quantity, auto_increment_lot: autoIncrementLot }),
    }),
  /** Apply the same partial field set to many spools. Usage/identity columns
   *  (weight_used, tag_uid, …) are ignored server-side. Internal inventory only. */
  bulkUpdateSpools: (spoolIds: number[], fields: Partial<Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>>) =>
    request<InventorySpool[]>('/inventory/spools/bulk-update', {
      method: 'PATCH',
      body: JSON.stringify({ spool_ids: spoolIds, fields }),
    }),
  bulkDeleteSpools: (spoolIds: number[]) =>
    request<BulkActionResult>('/inventory/spools/bulk-delete', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  bulkArchiveSpools: (spoolIds: number[]) =>
    request<BulkActionResult>('/inventory/spools/bulk-archive', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  bulkRestoreSpools: (spoolIds: number[]) =>
    request<BulkActionResult>('/inventory/spools/bulk-restore', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  updateSpool: (id: number, data: Partial<Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>>, labelKey?: string) =>
    request<InventorySpool>(`/inventory/spools/${id}${labelKey ? `?label_key=${encodeURIComponent(labelKey)}` : ''}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteSpool: (id: number) =>
    request<{ status: string }>(`/inventory/spools/${id}`, { method: 'DELETE' }),
  relinkSpoolKProfiles: (id: number) =>
    request<{ status: string; linked: number }>(`/inventory/spools/${id}/relink-kprofiles`, { method: 'POST' }),
  archiveSpool: (id: number) =>
    request<InventorySpool>(`/inventory/spools/${id}/archive`, { method: 'POST' }),
  restoreSpool: (id: number) =>
    request<InventorySpool>(`/inventory/spools/${id}/restore`, { method: 'POST' }),
  resetSpoolConsumedCounter: (id: number) =>
    request<InventorySpool>(`/inventory/spools/${id}/reset-consumed-counter`, { method: 'POST' }),
  bulkResetSpoolConsumedCounter: (spoolIds: number[]) =>
    request<BulkResetResult>(`/inventory/spools/reset-consumed-counter-bulk`, {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  getSpoolKProfiles: (spoolId: number) =>
    request<SpoolKProfile[]>(`/inventory/spools/${spoolId}/k-profiles`),
  saveSpoolKProfiles: (spoolId: number, profiles: SpoolKProfileInput[], labelKey?: string) =>
    request<SpoolKProfile[]>(`/inventory/spools/${spoolId}/k-profiles${labelKey ? `?label_key=${encodeURIComponent(labelKey)}` : ''}`, {
      method: 'PUT',
      body: JSON.stringify(profiles),
    }),

  // Spoolman Inventory proxy (unified UI when Spoolman is enabled — port of upstream PR #1241).
  getSpoolmanInventoryFilaments: () =>
    request<SpoolmanFilamentEntry[]>('/spoolman/inventory/filaments'),
  patchSpoolmanFilament: (filamentId: number, data: SpoolmanFilamentPatch) =>
    request<SpoolmanFilamentEntry>(`/spoolman/inventory/filaments/${filamentId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  getSpoolmanInventorySpools: (includeArchived = false) =>
    request<InventorySpool[]>(`/spoolman/inventory/spools?include_archived=${includeArchived}`),
  getSpoolmanInventorySpool: (id: number) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${id}`),
  createSpoolmanInventorySpool: (
    data: Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>,
  ) =>
    request<InventorySpool>('/spoolman/inventory/spools', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  bulkCreateSpoolmanInventorySpools: (
    data: Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>,
    quantity: number,
  ) =>
    request<SpoolmanBulkCreateResult | InventorySpool[]>(
      '/spoolman/inventory/spools/bulk',
      {
        method: 'POST',
        body: JSON.stringify({ spool: data, quantity }),
      },
    ),
  updateSpoolmanInventorySpool: (
    id: number,
    data: Partial<Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>>,
  ) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteSpoolmanInventorySpool: (id: number) =>
    request<SpoolmanDeleteResult>(`/spoolman/inventory/spools/${id}`, { method: 'DELETE' }),
  archiveSpoolmanInventorySpool: (id: number) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${id}/archive`, { method: 'POST' }),
  restoreSpoolmanInventorySpool: (id: number) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${id}/restore`, { method: 'POST' }),
  resetSpoolmanInventorySpoolConsumedCounter: (id: number) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${id}/reset-consumed-counter`, { method: 'POST' }),
  bulkUpdateSpoolmanInventorySpools: (
    spoolIds: number[],
    fields: Partial<Omit<InventorySpool, 'id' | 'archived_at' | 'created_at' | 'updated_at' | 'k_profiles'>>,
  ) =>
    request<SpoolmanBulkResult>('/spoolman/inventory/spools/bulk-update', {
      method: 'PATCH',
      body: JSON.stringify({ spool_ids: spoolIds, fields }),
    }),
  bulkDeleteSpoolmanInventorySpools: (spoolIds: number[]) =>
    request<SpoolmanBulkResult>('/spoolman/inventory/spools/bulk-delete', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  bulkArchiveSpoolmanInventorySpools: (spoolIds: number[]) =>
    request<SpoolmanBulkResult>('/spoolman/inventory/spools/bulk-archive', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  bulkRestoreSpoolmanInventorySpools: (spoolIds: number[]) =>
    request<SpoolmanBulkResult>('/spoolman/inventory/spools/bulk-restore', {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  bulkResetSpoolmanInventorySpoolConsumedCounter: (spoolIds: number[]) =>
    request<BulkResetResult>(`/spoolman/inventory/spools/reset-consumed-counter-bulk`, {
      method: 'POST',
      body: JSON.stringify({ spool_ids: spoolIds }),
    }),
  linkTagToSpoolmanSpool: (
    spoolId: number,
    data: { tag_uid?: string; tray_uuid?: string },
  ) =>
    request<InventorySpool>(`/spoolman/inventory/spools/${spoolId}/tag`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  syncSpoolmanSpoolWeight: (spoolId: number, weightGrams: number) =>
    request<{ status: string; weight_used: number }>(
      `/spoolman/inventory/spools/${spoolId}/weight`,
      {
        method: 'PATCH',
        body: JSON.stringify({ weight_grams: weightGrams }),
      },
    ),
  assignSpoolmanSlot: (data: {
    spoolman_spool_id: number;
    printer_id: number;
    ams_id: number;
    tray_id: number;
    // "This is a physical replacement" answer from the mid-pause prompt —
    // journals a usage-split boundary at the current layer (409 unless paused).
    mid_print_replacement?: boolean;
  }) =>
    request<SpoolmanSlotAssignResult>('/spoolman/inventory/slot-assignments', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  unassignSpoolmanSlot: (spoolmanSpoolId: number) =>
    request<InventorySpool>(`/spoolman/inventory/slot-assignments/${spoolmanSpoolId}`, {
      method: 'DELETE',
    }),
  getSpoolmanSlotAssignment: (printerId: number, amsId: number, trayId: number) =>
    request<InventorySpool | null>(
      `/spoolman/inventory/slot-assignments?printer_id=${printerId}&ams_id=${amsId}&tray_id=${trayId}`,
    ),
  getSpoolmanSlotAssignments: (printerId?: number) =>
    request<SpoolmanSlotAssignmentEnriched[]>(
      printerId !== undefined
        ? `/spoolman/inventory/slot-assignments/all?printer_id=${printerId}`
        : '/spoolman/inventory/slot-assignments/all',
    ),
  syncSpoolmanAmsWeights: () =>
    request<{ synced: number; skipped: number; skipped_printers?: number }>('/spoolman/inventory/sync-ams-weights', {
      method: 'POST',
    }),
  getSpoolmanKProfiles: (spoolId: number) =>
    request<SpoolKProfile[]>(`/spoolman/inventory/spools/${spoolId}/k-profiles`),
  saveSpoolmanKProfiles: (spoolId: number, profiles: SpoolKProfileInput[]) =>
    request<SpoolKProfile[]>(`/spoolman/inventory/spools/${spoolId}/k-profiles`, {
      method: 'PUT',
      body: JSON.stringify(profiles),
    }),

  // How the assign dialog should treat a mid-print assignment right now:
  // 'prompt' (paused — ask), 'optin' (running after a pause — checkbox),
  // 'none' (replacement physically impossible — plain assignment).
  /** ⚠️ Name the slot. A replacement charges what printed so far to the spool
   *  that came out, so a slot holding nothing cannot be one — without this the
   *  dialog asks an unanswerable question every time an empty slot is filled
   *  mid-print. A slot whose reel ran out still counts as holding one: the
   *  assignment is deliberately kept while the print runs. */
  getReplacementWindow: (printerId: number, amsId?: number, trayId?: number) =>
    request<{ mode: 'prompt' | 'optin' | 'none'; pause_layer: number | null }>(
      `/inventory/assignments/replacement-window/${printerId}` +
        (amsId != null && trayId != null ? `?ams_id=${amsId}&tray_id=${trayId}` : ''),
    ),
  getAssignments: (printerId?: number) =>
    request<SpoolAssignment[]>(`/inventory/assignments${printerId ? `?printer_id=${printerId}` : ''}`),
  assignSpool: (data: {
    spool_id: number;
    label_key?: string;
    printer_id: number;
    ams_id: number;
    tray_id: number;
    // See assignSpoolmanSlot — mid-pause "replacement" answer.
    mid_print_replacement?: boolean;
  }) =>
    request<SpoolAssignment>('/inventory/assignments', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  unassignSpool: (printerId: number, amsId: number, trayId: number, identity?: { spoolId: number; labelKey: string }) => {
    const query = identity ? `?spool_id=${identity.spoolId}&label_key=${encodeURIComponent(identity.labelKey)}` : '';
    return request<{ status: string }>(`/inventory/assignments/${printerId}/${amsId}/${trayId}${query}`, { method: 'DELETE' });
  },
  getSpoolCatalog: () =>
    request<SpoolCatalogEntry[]>('/inventory/catalog'),
  addCatalogEntry: (data: { name: string; weight: number }) =>
    request<SpoolCatalogEntry>('/inventory/catalog', { method: 'POST', body: JSON.stringify(data) }),
  updateCatalogEntry: (id: number, data: { name: string; weight: number }) =>
    request<SpoolCatalogEntry>(`/inventory/catalog/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteCatalogEntry: (id: number) =>
    request<{ status: string }>(`/inventory/catalog/${id}`, { method: 'DELETE' }),
  bulkDeleteCatalogEntries: (ids: number[]) =>
    request<{ deleted: number }>('/inventory/catalog/bulk-delete', { method: 'POST', body: JSON.stringify({ ids }) }),
  resetSpoolCatalog: () =>
    request<{ status: string }>('/inventory/catalog/reset', { method: 'POST' }),
  // Ordered here, once, for every consumer: the server's ORDER BY name puts
  // "Drybox 10" before "Drybox 2" and Ґ/Є/І/Ї outside the alphabet (upstream
  // 54af3146, adapted to our one place-order rule).
  getLocations: () =>
    request<StorageLocation[]>('/inventory/locations').then((locations) =>
      [...locations].sort(byLocationName((location) => location.name)),
    ),
  createLocation: (data: { name: string; identifier?: string | null }) =>
    request<StorageLocation>('/inventory/locations', { method: 'POST', body: JSON.stringify(data) }),
  updateLocation: (id: number, data: { name?: string; identifier?: string | null }) =>
    request<StorageLocation>(`/inventory/locations/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteLocation: (id: number) =>
    request<{ status: string }>(`/inventory/locations/${id}`, { method: 'DELETE' }),
  getColorCatalog: () =>
    request<ColorCatalogEntry[]>('/inventory/colors'),
  getColorNameMap: () =>
    request<{
      colors: Record<string, string>;
      by_material?: Record<string, string>;
      bambu?: Array<{ hex: string; name: string; material: string }>;
      preset_materials?: Record<string, string>;
    }>('/inventory/colors/map'),
  addColorEntry: (data: { manufacturer: string; color_name: string; hex_color: string; material: string | null; extra_colors?: string | null; effect_type?: string | null }) =>
    request<ColorCatalogEntry>('/inventory/colors', { method: 'POST', body: JSON.stringify(data) }),
  updateColorEntry: (id: number, data: { manufacturer: string; color_name: string; hex_color: string; material: string | null; extra_colors?: string | null; effect_type?: string | null }) =>
    request<ColorCatalogEntry>(`/inventory/colors/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteColorEntry: (id: number) =>
    request<{ status: string }>(`/inventory/colors/${id}`, { method: 'DELETE' }),
  bulkDeleteColorEntries: (ids: number[]) =>
    request<{ deleted: number }>('/inventory/colors/bulk-delete', { method: 'POST', body: JSON.stringify({ ids }) }),
  resetColorCatalog: () =>
    request<{ status: string }>('/inventory/colors/reset', { method: 'POST' }),
  lookupColor: (manufacturer: string, colorName: string, material?: string) =>
    request<ColorLookupResult>(`/inventory/colors/lookup?manufacturer=${encodeURIComponent(manufacturer)}&color_name=${encodeURIComponent(colorName)}${material ? `&material=${encodeURIComponent(material)}` : ''}`),
  searchColors: (manufacturer?: string, material?: string) =>
    request<ColorCatalogEntry[]>(`/inventory/colors/search?${manufacturer ? `manufacturer=${encodeURIComponent(manufacturer)}` : ''}${manufacturer && material ? '&' : ''}${material ? `material=${encodeURIComponent(material)}` : ''}`),
  // move: take the tag from the spool that has it instead of a 409. A slot:
  // also assign the spool there, as an RFID match does (upstream #3658).
  linkTagToSpool: (spoolId: number, data: {
    tag_uid?: string;
    tray_uuid?: string;
    tag_type?: string;
    data_origin?: string;
    move?: boolean;
    source_spool_id?: number;
    printer_id?: number;
    ams_id?: number;
    tray_id?: number;
  }) =>
    request<InventorySpool>(`/inventory/spools/${spoolId}/link-tag`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  getSpoolUsageHistory: (spoolId: number, limit = 50) =>
    request<SpoolUsageRecord[]>(`/inventory/spools/${spoolId}/usage?limit=${limit}`),
  /** Farm-wide usage history, PAGED — the History view's one feed (2026-09-01).
   *
   *  ⚠️ `page` is mandatory here and is set below whatever the caller passes.
   *  The unpaged form of this endpoint answers a flat array honouring only
   *  `limit`, and its last client caller was the ForecastPanel's 5000-row
   *  download that the forecast-server-side cycle deleted; two tests still pin
   *  that nothing fetches it that way. Reaching this table from the browser is
   *  fine — reaching all of it at once is what was wrong. */
  getUsageHistory: (params: UsageHistoryParams = {}) =>
    request<SpoolUsagePage>(`/inventory/usage?${usageHistoryQuery(params)}`),
  /** The History view's dropdown options — computed over every usage row, not
   *  over the current selection, so narrowing one filter never empties another. */
  getUsageHistoryFacets: () => request<SpoolUsageFacets>('/inventory/usage/facets'),
  clearSpoolUsageHistory: (spoolId: number) =>
    request<InventorySpool>(`/inventory/spools/${spoolId}/usage`, { method: 'DELETE' }),
  deleteSpoolUsageRecord: (spoolId: number, usageId: number) =>
    request<InventorySpool>(`/inventory/spools/${spoolId}/usage/${usageId}`, { method: 'DELETE' }),
  // Spoolman mode: the same views over the Spoolman spools' own usage rows.
  // A separate table and separate doors — neither inventory reads the other's
  // history. Clearing or deleting here is bookkeeping only: the spool's weight
  // in Spoolman is not changed.
  getSpoolmanUsageHistory: (params: UsageHistoryParams = {}) =>
    request<SpoolUsagePage>(`/spoolman/inventory/usage?${usageHistoryQuery({ ...params, archived: undefined })}`),
  getSpoolmanUsageHistoryFacets: () => request<SpoolUsageFacets>('/spoolman/inventory/usage/facets'),
  getSpoolmanSpoolUsageHistory: (spoolId: number, limit = 50) =>
    request<SpoolUsageRecord[]>(`/spoolman/inventory/spools/${spoolId}/usage?limit=${limit}`),
  clearSpoolmanSpoolUsageHistory: (spoolId: number) =>
    request<{ status: string; deleted: number }>(`/spoolman/inventory/spools/${spoolId}/usage`, { method: 'DELETE' }),
  deleteSpoolmanSpoolUsageRecord: (spoolId: number, usageId: number) =>
    request<{ status: string }>(`/spoolman/inventory/spools/${spoolId}/usage/${usageId}`, { method: 'DELETE' }),
  getSpoolmanUsageSource: () => request<SpoolmanUsageSourceState>('/spoolman/inventory/usage/source'),
  keepPreviousSpoolmanUsageSource: () =>
    request<SpoolmanUsageSourceState>('/spoolman/inventory/usage/source/keep-previous', { method: 'POST' }),
  syncWeightsFromAms: () =>
    request<{ synced: number; skipped: number; skipped_printers?: number }>('/inventory/sync-ams-weights', { method: 'POST' }),
  // Stock forecasting + shopping list (upstream #1184)
  getSkuSettings: () =>
    request<FilamentSkuSettings[]>('/inventory/sku-settings'),
  upsertSkuSettings: (data: Omit<FilamentSkuSettings, 'id'>) =>
    request<FilamentSkuSettings>('/inventory/sku-settings', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  getShoppingList: () =>
    request<ShoppingListItem[]>('/inventory/shopping-list'),
  addToShoppingList: (data: ShoppingListItemCreate) =>
    request<ShoppingListItem>('/inventory/shopping-list', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  removeFromShoppingList: (id: number) =>
    request<{ status: string }>(`/inventory/shopping-list/${id}`, { method: 'DELETE' }),
  clearShoppingList: () =>
    request<{ deleted: number }>('/inventory/shopping-list', { method: 'DELETE' }),
  updateShoppingListStatus: (id: number, status: 'pending' | 'purchased' | 'received') =>
    request<ShoppingListItem>(`/inventory/shopping-list/${id}/status`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    }),
  // ── Server-computed forecast (task 4, 2026-08-29 forecast-server-side) ────
  // The four feeds the Forecast tab renders from — every number computed by
  // the backend forecast_engine; the panel sends its table state as params.
  getForecast: (params: ForecastListParams = {}) => {
    const qs = new URLSearchParams();
    if (params.sort_by) qs.set('sort_by', params.sort_by);
    if (params.material) qs.set('material', params.material);
    if (params.brand) qs.set('brand', params.brand);
    if (params.alerts_only) qs.set('alerts_only', 'true');
    qs.set('page', String(params.page ?? 1));
    if (params.all) {
      qs.set('all', 'true');
    } else if (params.per_page) {
      qs.set('per_page', String(params.per_page));
    }
    return request<ForecastListPage>(`/inventory/forecast?${qs}`);
  },
  getForecastChart: (days: 7 | 30 | 180) =>
    request<ForecastChartResponse>(`/inventory/forecast/chart?days=${days}`),
  getForecastLogistics: () => request<ForecastLogisticsRow[]>('/inventory/forecast/logistics'),
  /** Server-generated shopping-list CSV via the house binary-download idiom
   *  (direct fetch + blob + anchor; request() would try to JSON-parse the body). */
  downloadShoppingListCsv: async (): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/inventory/shopping-list/export.csv`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const disposition = response.headers.get('Content-Disposition');
    const filename = parseContentDispositionFilename(disposition) || 'shopping-list.csv';
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },
  getFilamentPresets: () =>
    request<SlicerSetting[]>('/cloud/filaments'),

  // Updates
  getVersion: () => request<VersionInfo>('/updates/version'),
  /** BamDude's LICENSE or the installation's THIRD_PARTY_NOTICES.txt; 404 `notices_not_shipped` when it has none. */
  getLicenceText: (kind: 'license' | 'third-party') =>
    request<{ name: string; text: string }>(`/about/licenses/${kind}`),
  checkForUpdates: () => request<UpdateCheckResult>('/updates/check'),
  applyUpdate: (tagName?: string) =>
    request<{ success: boolean; message: string; target_ref?: string; status?: UpdateStatus; is_docker?: boolean; is_ha_addon?: boolean; is_windows_installer?: boolean }>('/updates/apply', {
      method: 'POST',
      body: JSON.stringify(tagName ? { tag_name: tagName } : {}),
    }),
  getUpdateStatus: () => request<UpdateStatus>('/updates/status'),

  // Maintenance
  getMaintenanceTypes: () => request<MaintenanceType[]>('/maintenance/types'),
  createMaintenanceType: (data: MaintenanceTypeCreate) =>
    request<MaintenanceType>('/maintenance/types', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateMaintenanceType: (id: number, data: Partial<MaintenanceTypeCreate>) =>
    request<MaintenanceType>(`/maintenance/types/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteMaintenanceType: (id: number) =>
    request<{ status: string }>(`/maintenance/types/${id}`, { method: 'DELETE' }),
  restoreDefaultMaintenanceTypes: () =>
    request<{ restored: number }>(`/maintenance/types/restore-defaults`, { method: 'POST' }),
  getMaintenanceOverview: () => request<PrinterMaintenanceOverview[]>('/maintenance/overview'),
  getPrinterMaintenance: (printerId: number) =>
    request<PrinterMaintenanceOverview>(`/maintenance/printers/${printerId}`),
  updateMaintenanceItem: (itemId: number, data: { custom_interval_hours?: number | null; custom_interval_type?: MaintenanceIntervalType | null; enabled?: boolean }) =>
    request<MaintenanceStatus>(`/maintenance/items/${itemId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  performMaintenance: (itemId: number, notes?: string) =>
    request<MaintenanceStatus>(`/maintenance/items/${itemId}/perform`, {
      method: 'POST',
      body: JSON.stringify({ notes }),
    }),
  getMaintenanceHistory: (itemId: number) =>
    request<MaintenanceHistory[]>(`/maintenance/items/${itemId}/history`),
  getAllMaintenanceHistory: (page?: number, perPage?: number, sortBy?: string, sortDir?: string, printerId?: number) => {
    const params = new URLSearchParams();
    if (page) params.set('page', String(page));
    if (perPage) params.set('per_page', String(perPage));
    if (sortBy) params.set('sort_by', sortBy);
    if (sortDir) params.set('sort_dir', sortDir);
    if (printerId) params.set('printer_id', String(printerId));
    return request<MaintenanceHistoryPage>(`/maintenance/history?${params}`);
  },
  // N09: cleanup — entries older than N days (of one printer, or of all in reach), or one entry.
  clearMaintenanceHistory: (olderThanDays: number, printerId?: number) => {
    const params = new URLSearchParams({ older_than_days: String(olderThanDays) });
    if (printerId) params.set('printer_id', String(printerId));
    return request<{ deleted: number }>(`/maintenance/history?${params}`, { method: 'DELETE' });
  },
  deleteMaintenanceHistoryEntry: (entryId: number) =>
    request<{ deleted: number }>(`/maintenance/history/${entryId}`, { method: 'DELETE' }),
  getMaintenanceSummary: (options?: { signal?: AbortSignal }) => request<MaintenanceSummary>('/maintenance/summary', { signal: options?.signal }),
  setPrinterHours: (printerId: number, totalHours: number) =>
    request<{ printer_id: number; total_hours: number; archive_hours: number; offset_hours: number }>(
      `/maintenance/printers/${printerId}/hours?total_hours=${totalHours}`,
      { method: 'PATCH' }
    ),
  assignMaintenanceType: (printerId: number, typeId: number) =>
    request<MaintenanceStatus>(`/maintenance/printers/${printerId}/assign/${typeId}`, {
      method: 'POST',
    }),
  removeMaintenanceItem: (itemId: number) =>
    request<{ status: string }>(`/maintenance/items/${itemId}`, {
      method: 'DELETE',
    }),

  // -- Extended maintenance: the downtime journal --
  getDowntimeRecords: (query: DowntimeRecordQuery = {}) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
    }
    const qs = params.toString();
    return request<DowntimeRecordPage>(`/downtime/records${qs ? `?${qs}` : ''}`);
  },
  getDowntimeSummary: () => request<DowntimeSummary>('/downtime/summary'),
  getDowntimeStats: (query: DowntimeStatsQuery) => request<DowntimeStats>(`/downtime/stats${queryString(query)}`),
  getDowntimeRecord: (recordId: number) => request<DowntimeRecordDetail>(`/downtime/records/${recordId}`),
  getDowntimeWaits: (query: DowntimeWaitQuery = {}) => request<DowntimeWaitPage>(`/downtime/waits${queryString(query)}`),
  updateDowntimeWait: (waitId: number, data: DowntimeWaitUpdate) =>
    request<DowntimeWait>(`/downtime/waits/${waitId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  getDowntimeWaitStats: (query: DowntimeWaitStatsQuery) =>
    request<DowntimeWaitStats>(`/downtime/waits/stats${queryString(query)}`),
  /** A person's record: open (no `ended_at`) or backdated and closed. 409 `record_already_open` beside an open one. */
  createDowntimeRecord: (data: DowntimeRecordCreate) =>
    request<DowntimeRecordDetail>('/downtime/records', { method: 'POST', body: JSON.stringify(data) }),
  updateDowntimeRecord: (recordId: number, data: DowntimeRecordUpdate) =>
    request<DowntimeRecordDetail>(`/downtime/records/${recordId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  /** Close now, or at the moment named. */
  closeDowntimeRecord: (recordId: number, endedAt?: string | null) =>
    request<DowntimeRecordDetail>(`/downtime/records/${recordId}/close`, {
      method: 'POST',
      body: JSON.stringify({ ended_at: endedAt ?? null }),
    }),
  /** Mark (or unmark) «not a downtime»; `excludeHms` also puts its HMS code on the farm's list. */
  markNotDowntime: (recordId: number, value: boolean, excludeHms = false) =>
    request<{ record: DowntimeRecordDetail; excluded_pattern: string | null }>(
      `/downtime/records/${recordId}/not-downtime`,
      { method: 'POST', body: JSON.stringify({ value, exclude_hms: excludeHms }) },
    ),
  /** One cause for several records, all or nothing. */
  setDowntimeCauseBulk: (recordIds: number[], causeId: number, description?: string | null) =>
    request<{ updated: number }>('/downtime/records/bulk-cause', {
      method: 'POST',
      body: JSON.stringify({ record_ids: recordIds, cause_id: causeId, description: description ?? null }),
    }),
  /** Tick maintenance tasks done from the record (each is a reset, recorded against the record). */
  completeDowntimeTasks: (recordId: number, itemIds: number[]) =>
    request<DowntimeRecordDetail>(`/downtime/records/${recordId}/tasks`, {
      method: 'POST',
      body: JSON.stringify({ item_ids: itemIds }),
    }),
  removeDowntimeUsedPart: (recordId: number, partId: number) =>
    request<DowntimeRecordDetail>(`/downtime/records/${recordId}/parts/${partId}`, { method: 'DELETE' }),
  deleteDowntimeRecord: (recordId: number) =>
    request<{ deleted: number }>(`/downtime/records/${recordId}`, { method: 'DELETE' }),
  /** One photo per request (PNG, JPEG or WebP); saved again without its metadata. */
  uploadDowntimePhoto: (recordId: number, file: File, caption?: string | null) => {
    const formData = new FormData();
    formData.append('file', file);
    if (caption) formData.append('caption', caption);
    return sendForm<DowntimePhoto>(`/downtime/records/${recordId}/photos`, formData);
  },
  updateDowntimePhoto: (recordId: number, photoId: number, caption: string | null) =>
    request<DowntimePhoto>(`/downtime/records/${recordId}/photos/${photoId}`, {
      method: 'PATCH',
      body: JSON.stringify({ caption }),
    }),
  deleteDowntimePhoto: (recordId: number, photoId: number) =>
    request<{ deleted: number }>(`/downtime/records/${recordId}/photos/${photoId}`, { method: 'DELETE' }),
  /** A photo full size, and its small copy — `<img>` URLs, so they carry the media token. */
  getDowntimePhotoUrl: (recordId: number, photoId: number) =>
    withMediaToken(`${API_BASE}/downtime/records/${recordId}/photos/${photoId}/image`),
  getDowntimePhotoThumbnailUrl: (recordId: number, photoId: number) =>
    withMediaToken(`${API_BASE}/downtime/records/${recordId}/photos/${photoId}/thumbnail`),
  /** The causes; the editor asks the archived ones too. */
  /** With a scope, only the causes the server offers for that printer or for every one of those records. */
  getDowntimeCauses: (includeArchived = false, scope?: DowntimeCauseScope) => {
    const params = new URLSearchParams();
    if (includeArchived) params.set('include_archived', 'true');
    if (scope && 'printerId' in scope) params.set('printer_id', String(scope.printerId));
    if (scope && 'recordIds' in scope) scope.recordIds.forEach((id) => params.append('record_id', String(id)));
    const query = params.toString();
    return request<DowntimeCause[]>(`/downtime/causes${query ? `?${query}` : ''}`);
  },
  createDowntimeCause: (data: DowntimeCauseWrite & { name: string; category: DowntimeCauseCategory }) =>
    request<DowntimeCause>('/downtime/causes', { method: 'POST', body: JSON.stringify(data) }),
  updateDowntimeCause: (causeId: number, data: DowntimeCauseWrite) =>
    request<DowntimeCause>(`/downtime/causes/${causeId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  getDowntimeHmsExclusions: () => request<DowntimeHmsExclusion[]>('/downtime/hms-exclusions'),
  /** 409 `pattern_exists` when the code is already on the list. */
  addDowntimeHmsExclusion: (pattern: string, note?: string | null) =>
    request<DowntimeHmsExclusion>('/downtime/hms-exclusions', {
      method: 'POST',
      body: JSON.stringify({ pattern, note: note ?? null }),
    }),
  removeDowntimeHmsExclusion: (exclusionId: number) =>
    request<{ deleted: number }>(`/downtime/hms-exclusions/${exclusionId}`, { method: 'DELETE' }),

  // -- Extended maintenance: the spare-parts catalog --
  getSparePartGroups: (includeArchived = false) =>
    request<SparePartGroup[]>(`/spare-parts/groups${includeArchived ? '?include_archived=true' : ''}`),
  createSparePartGroup: (data: SparePartGroupCreate) =>
    request<SparePartGroup>('/spare-parts/groups', { method: 'POST', body: JSON.stringify(data) }),
  updateSparePartGroup: (groupId: number, data: SparePartGroupUpdate) =>
    request<SparePartGroup>(`/spare-parts/groups/${groupId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  addSparePartCharacteristic: (groupId: number, data: { name: string; numeric?: boolean }) =>
    request<SparePartCharacteristic>(`/spare-parts/groups/${groupId}/characteristics`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateSparePartCharacteristic: (characteristicId: number, data: SparePartCharacteristicUpdate) =>
    request<SparePartCharacteristic>(`/spare-parts/characteristics/${characteristicId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  /** 409 `characteristic_in_use` while the catalog has values for it. */
  removeSparePartCharacteristic: (characteristicId: number) =>
    request<{ deleted: number }>(`/spare-parts/characteristics/${characteristicId}`, { method: 'DELETE' }),
  getSparePartItems: (query: SparePartItemQuery = {}) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== '') params.set(key, String(value));
    }
    const qs = params.toString();
    return request<SparePartItem[]>(`/spare-parts/items${qs ? `?${qs}` : ''}`);
  },
  /** The item these values name: the one already in the catalog (`created` false), or a new one. */
  findOrCreateSparePart: (data: SparePartItemCreate) =>
    request<{ item: SparePartItem; created: boolean }>('/spare-parts/items', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** 409 `item_identity_taken` (with `item_id`) when another item already has these values. */
  updateSparePart: (itemId: number, data: SparePartItemUpdate) =>
    request<SparePartItem>(`/spare-parts/items/${itemId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  getSparePartValueSuggestions: (characteristicId: number, q?: string) => {
    const params = new URLSearchParams({ characteristic_id: String(characteristicId) });
    if (q) params.set('q', q);
    return request<string[]>(`/spare-parts/suggestions/values?${params}`);
  },
  getSparePartManufacturerSuggestions: (groupId?: number, q?: string) => {
    const params = new URLSearchParams();
    if (groupId !== undefined) params.set('group_id', String(groupId));
    if (q) params.set('q', q);
    const qs = params.toString();
    return request<string[]>(`/spare-parts/suggestions/manufacturers${qs ? `?${qs}` : ''}`);
  },

  // -- Extended maintenance: the spare-parts stock (stage B) --
  getSparePartStock: (query: SparePartStockQuery = {}) =>
    request<SparePartStockPage>(`/spare-parts/stock${queryString(query)}`),
  getSparePartStockSummary: () => request<SparePartStockSummary>('/spare-parts/stock/summary'),
  getSparePartItemStock: (itemId: number) => request<SparePartItemStock>(`/spare-parts/items/${itemId}/stock`),
  getSparePartActs: (query: SparePartActQuery = {}) => request<SparePartActPage>(`/spare-parts/acts${queryString(query)}`),
  getSparePartAct: (actId: number) => request<SparePartActDetail>(`/spare-parts/acts/${actId}`),
  receiveSpareParts: (data: SparePartReceipt) =>
    request<SparePartActsWritten>('/spare-parts/acts/receipt', { method: 'POST', body: JSON.stringify(data) }),
  /** 409 `not_enough_stock` (with `available`) when a line asks more than is there. */
  writeOffSpareParts: (data: SparePartWriteOff) =>
    request<SparePartActsWritten>('/spare-parts/acts/write-off', { method: 'POST', body: JSON.stringify(data) }),
  /** 409 `stock_changed` when the stock moved since the dialog read it. */
  countSpareParts: (data: SparePartInventory) =>
    request<SparePartActsWritten>('/spare-parts/acts/inventory', { method: 'POST', body: JSON.stringify(data) }),
  /** 409 `act_effect_changed` once what the act did has moved on; `spare_parts:manage`. */
  reverseSparePartAct: (actId: number, note?: string | null) =>
    request<SparePartActsWritten>(`/spare-parts/acts/${actId}/reverse`, {
      method: 'POST',
      body: JSON.stringify({ note: note ?? null }),
    }),
  /** Each item's service life: the mean hours of its retired parts and how many are on printers now. */
  getSparePartLife: (query: SparePartLifeQuery = {}) =>
    request<SparePartLifePage>(`/spare-parts/life${queryString(query)}`),
  /** Each consumable's last replacement on the printer: its newest standing repair write-off there. */
  getSparePartLastRepairs: (printerId: number) =>
    request<{ items: SparePartLastRepair[] }>(`/spare-parts/last-repairs${queryString({ printer_id: printerId })}`),
  getSparePartInstallations: (query: SparePartInstallationQuery = {}) =>
    request<SparePartInstallation[]>(`/spare-parts/installations${queryString(query)}`),
  getSparePartPlaces: (printerId?: number, q?: string) =>
    request<string[]>(`/spare-parts/installations/places${queryString({ printer_id: printerId, q })}`),
  installSparePart: (data: SparePartInstall) =>
    request<SparePartActsWritten>('/spare-parts/installations', { method: 'POST', body: JSON.stringify(data) }),
  installSparePartBeforeTracking: (data: SparePartBeforeTracking) =>
    request<SparePartActsWritten>('/spare-parts/installations/before-tracking', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  removeSparePartInstallation: (
    installationId: number,
    data: { destination: SparePartDestination; downtime_record_id?: number | null },
  ) =>
    request<SparePartActsWritten>(`/spare-parts/installations/${installationId}/remove`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  previewSparePartInstall: (query: {
    item_id: number;
    printer_id?: number | null;
    carrier_instance_id?: number | null;
    instance_id?: number | null;
  }) => request<SparePartInstallPreview>(`/spare-parts/installations/preview${queryString(query)}`),
  getInstanceValuation: (instanceId: number) =>
    request<InstanceValuation>(`/spare-parts/instances/${instanceId}/valuation`),
  commissionInstance: (instanceId: number, body: InstanceCommission) =>
    request<InstanceValuation>(`/spare-parts/instances/${instanceId}/valuation/commission`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  revalueInstance: (instanceId: number, body: InstanceRevaluation) =>
    request<InstanceValuation>(`/spare-parts/instances/${instanceId}/valuation/revaluations`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deleteInstanceValuation: (instanceId: number, valuationId: number) =>
    request<InstanceValuation>(`/spare-parts/instances/${instanceId}/valuation/valuations/${valuationId}`, {
      method: 'DELETE',
    }),
  discardPendingPrice: (pendingId: number) =>
    request<{ ok: boolean }>(`/spare-parts/pending-prices/${pendingId}/discard`, { method: 'POST' }),
  getAccessoryMarks: (printerId: number) => request<AccessoryMarks>(`/printers/${printerId}/accessory-marks`),
  updateSparePartInstance: (instanceId: number, data: { label?: string | null; serial?: string | null }) =>
    request<{ id: number; code: string; label: string | null; serial: string | null; state: SparePartInstanceState }>(
      `/spare-parts/instances/${instanceId}`,
      { method: 'PATCH', body: JSON.stringify(data) },
    ),

  // WebSocket connection token (GHSA-r2qv follow-up). Browsers can't send an
  // Authorization header on a WebSocket upgrade, so the SPA mints a short-lived
  // token here and passes it to /api/v1/ws as ?token=.
  getWebSocketToken: () =>
    request<{ token: string }>('/auth/ws-token', { method: 'POST' }),
  // For `<img>`/`<video>` media that is not the camera (audit D9 a2). Any
  // signed-in user may mint one; `useStreamTokenSync` keeps it fresh.
  getMediaToken: () =>
    request<{ token: string }>('/auth/media-token', { method: 'POST' }),

  // Camera
  getCameraStreamToken: () =>
    request<{ token: string }>('/printers/camera/stream-token', { method: 'POST' }),
  getCameraStreamUrl: (printerId: number, fps = 10) =>
    withStreamToken(`${API_BASE}/printers/${printerId}/camera/stream?fps=${fps}`),
  getCameraSnapshotUrl: (printerId: number) =>
    withStreamToken(`${API_BASE}/printers/${printerId}/camera/snapshot`),
  testCameraConnection: (printerId: number) =>
    request<{ success: boolean; message?: string; error?: string }>(`/printers/${printerId}/camera/test`),
  getCameraStatus: (printerId: number) =>
    request<CameraStreamStatus>(`/printers/${printerId}/camera/status`),
  /** The stream status of whatever a view shows — a printer's camera or a camera of its own. */
  getCameraSourceStatus: (source: CameraSource, viewer?: string) =>
    request<CameraStreamStatus>(statusApiPath(source, viewer)),
  // Camera diagnostic (#1395 follow-up) — staged check the operator
  // can run inline to self-diagnose "connection lost" before opening a
  // ticket. The modal renders one row per stage and looks up the
  // summary_code in i18n.
  diagnoseCamera: (printerId: number) =>
    request<CameraDiagnoseResult>(`/printers/${printerId}/camera/diagnose`, { method: 'POST' }),
  // Connection diagnostic (#1465 / triage): GET runs it for a saved printer,
  // POST runs the pre-save Add-Printer variant. Each check's id + status
  // resolve a localized title/fix under `diagnostic.check.*`.
  diagnosePrinter: (printerId: number) =>
    request<PrinterDiagnosticResult>(`/printers/${printerId}/diagnostic`),
  diagnoseConnection: (body: {
    ip_address: string;
    serial_number?: string;
    access_code?: string;
    // The form's model picks the camera port to probe; without one both are.
    model?: string;
  }) =>
    request<PrinterDiagnosticResult>('/printers/diagnostic', {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Plate Detection - Multi-reference calibration (stores up to 5 references per printer)
  checkPlateEmpty: (printerId: number, options?: { useExternal?: boolean; includeDebugImage?: boolean }) => {
    const params = new URLSearchParams();
    // #1359: only forward use_external when the caller explicitly sets
    // it. Omitted → backend derives the default from the printer's
    // external_camera_enabled setting so calibration and runtime checks
    // use the same camera.
    if (options?.useExternal !== undefined) {
      params.set('use_external', String(options.useExternal));
    }
    params.set('include_debug_image', String(options?.includeDebugImage ?? false));
    return request<PlateDetectionResult>(
      `/printers/${printerId}/camera/check-plate?${params.toString()}`
    );
  },
  getPlateDetectionStatus: (printerId: number) => {
    return request<PlateDetectionStatus & { chamber_light?: boolean }>(
      `/printers/${printerId}/camera/plate-detection/status`
    );
  },
  calibratePlateDetection: (printerId: number, options?: { label?: string; useExternal?: boolean }) => {
    const params = new URLSearchParams();
    if (options?.label) params.set('label', options.label);
    // #1359: only forward use_external when explicitly set; backend
    // defaults from printer.external_camera_enabled otherwise.
    if (options?.useExternal !== undefined) {
      params.set('use_external', String(options.useExternal));
    }
    return request<CalibrationResult & { index: number }>(
      `/printers/${printerId}/camera/plate-detection/calibrate?${params.toString()}`,
      { method: 'POST' }
    );
  },
  deletePlateCalibration: (printerId: number) => {
    return request<CalibrationResult>(
      `/printers/${printerId}/camera/plate-detection/calibrate`,
      { method: 'DELETE' }
    );
  },
  getPlateReferences: (printerId: number) => {
    return request<{
      references: PlateReference[];
      max_references: number;
    }>(`/printers/${printerId}/camera/plate-detection/references`);
  },
  getPlateReferenceThumbnailUrl: (printerId: number, index: number) => {
    return withStreamToken(`${API_BASE}/printers/${printerId}/camera/plate-detection/references/${index}/thumbnail`);
  },
  updatePlateReferenceLabel: (printerId: number, index: number, label: string) => {
    const params = new URLSearchParams();
    params.set('label', label);
    return request<{ success: boolean; index: number; label: string }>(
      `/printers/${printerId}/camera/plate-detection/references/${index}?${params.toString()}`,
      { method: 'PUT' }
    );
  },
  deletePlateReference: (printerId: number, index: number) => {
    return request<{ success: boolean; message: string }>(
      `/printers/${printerId}/camera/plate-detection/references/${index}`,
      { method: 'DELETE' }
    );
  },

  // External Links
  getExternalLinks: () => request<ExternalLink[]>('/external-links/'),
  getExternalLink: (id: number) => request<ExternalLink>(`/external-links/${id}`),
  createExternalLink: (data: ExternalLinkCreate) =>
    request<ExternalLink>('/external-links/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateExternalLink: (id: number, data: ExternalLinkUpdate) =>
    request<ExternalLink>(`/external-links/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteExternalLink: (id: number) =>
    request<{ message: string }>(`/external-links/${id}`, { method: 'DELETE' }),
  reorderExternalLinks: (ids: number[]) =>
    request<ExternalLink[]>('/external-links/reorder', {
      method: 'PUT',
      body: JSON.stringify({ ids }),
    }),
  uploadExternalLinkIcon: async (id: number, file: File): Promise<ExternalLink> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/external-links/${id}/icon`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  deleteExternalLinkIcon: (id: number) =>
    request<ExternalLink>(`/external-links/${id}/icon`, { method: 'DELETE' }),
  getExternalLinkIconUrl: (id: number) => `${API_BASE}/external-links/${id}/icon`,

  getProjectArchives: (id: number, limit = 100, offset = 0) =>
    request<Archive[]>(`/projects/${id}/archives?limit=${limit}&offset=${offset}`),
  removeArchivesFromProject: (projectId: number, archiveIds: number[]) =>
    request<{ message: string }>(`/projects/${projectId}/remove-archives`, {
      method: 'POST',
      body: JSON.stringify({ archive_ids: archiveIds }),
    }),
  getOrderPrintParts: (orderId: number, archiveId: number) =>
    request<OrderPrintDefects>(`/projects/${orderId}/archives/${archiveId}/parts`),
  recordOrderPrintDefects: (orderId: number, archiveId: number, body: DefectsWriteBody) =>
    request<OrderPrintDefects>(`/projects/${orderId}/archives/${archiveId}/defects`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),

  // Orders (projects redesign, pass 2)
  //
  // The UI calls them orders; the endpoints are still `/projects/*` — including
  // the two archive calls just above. Every one
  // of the mutating calls answers with the WHOLE order — figures included —
  // because a line edit moves the totals, so callers replace the cached order
  // rather than patching a field into it.
  getOrders: (params: OrderListParams = {}) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set('status', params.status);
    if (params.customer_id != null) qs.set('customer_id', String(params.customer_id));
    if (params.product_id != null) qs.set('product_id', String(params.product_id));
    if (params.stage) qs.set('stage', params.stage);
    if (params.responsible_id != null) qs.set('responsible_id', String(params.responsible_id));
    return request<OrderListItem[]>(`/projects/?${qs}`);
  },
  /** The orders page's list — the only caller that sends `page` (spec projects-lists-parity). */
  getOrdersPaged: (params: OrderListParams & PagedListParams) => {
    const qs = new URLSearchParams();
    if (params.status) qs.set('status', params.status);
    if (params.customer_id != null) qs.set('customer_id', String(params.customer_id));
    if (params.product_id != null) qs.set('product_id', String(params.product_id));
    if (params.stage) qs.set('stage', params.stage);
    if (params.responsible_id != null) qs.set('responsible_id', String(params.responsible_id));
    return request<OrderListPage>(`/projects/?${pagedSearchParams(qs, params)}`);
  },
  /** The kanban (spec workshop-order-views, rule 5) — the list's filters but status, stage and page. */
  getOrderBoard: (filters: OrderViewFilters) => request<OrderBoard>(`/projects/board?${orderViewQuery(filters)}`),
  /** One order's live work in both queue tiers — the rows its tiles count (spec workshop-order-queue). */
  getOrderQueue: (id: number) => request<OrderQueueTiers>(`/projects/${id}/queue`),
  /** The deadlines board — one forecast walk per request (rule 15). */
  getOrderDeadlines: ({ start, days, ...filters }: OrderViewFilters & { start: string; days?: number }) =>
    request<OrderDeadlines>(`/projects/deadlines?${orderViewQuery(filters, { start, days: String(days ?? 14) })}`),
  /** Set an active order's stage by hand (spec workshop-order-stage, rule 4). */
  setOrderStage: (id: number, stage: OrderStage) =>
    request<Order>(`/projects/${id}/stage`, { method: 'PUT', body: JSON.stringify({ stage }) }),
  /** Every active user — who may be made responsible for an order. */
  getOrderAssignees: () => request<OrderAssignee[]>('/projects/assignees'),
  /** The orders page's tiles — the whole farm, whatever the list is filtered by. */
  getOrdersSummary: () => request<OrdersSummary>('/projects/summary'),
  getProjectsNavBadges: () => request<ProjectsNavBadges>('/projects/nav-badges'),
  getOrder: (id: number) => request<Order>(`/projects/${id}`),
  createOrder: (data: OrderCreate) =>
    request<Order>('/projects/', { method: 'POST', body: JSON.stringify(data) }),
  updateOrder: (id: number, data: OrderUpdate) =>
    request<Order>(`/projects/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  getOrderCancelPreview: (id: number) => request<CancelPreview>(`/projects/${id}/cancel-preview`),
  deleteOrder: (id: number, options?: { onlyIfUnsubmitted: boolean }) =>
    request<{ message: string }>(`/projects/${id}${options?.onlyIfUnsubmitted ? '?only_if_unsubmitted=true' : ''}`, { method: 'DELETE' }),
  duplicateOrder: (id: number, name?: string) =>
    request<Order>(`/projects/${id}/duplicate`, {
      method: 'POST',
      body: JSON.stringify({ name: name ?? null }),
    }),
  /** Change a line's options and counts; the reservation follows the new kit. */
  setLineConfiguration: (orderId: number, lineId: number, data: LineConfigurationBody) =>
    request<Order>(`/projects/${orderId}/lines/${lineId}/configuration`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  /** The same change as a dry run: what it would do, nothing written. */
  previewLineConfiguration: (orderId: number, lineId: number, data: LineConfigurationBody) =>
    request<LineConfigurationImpact>(`/projects/${orderId}/lines/${lineId}/configuration`, {
      method: 'PUT',
      body: JSON.stringify({ ...data, dry_run: true }),
    }),
  getLinePartCandidates: (orderId: number, lineId: number) =>
    request<LinePartCandidates>(`/projects/${orderId}/lines/${lineId}/part-candidates`),
  addLinePart: (orderId: number, lineId: number, data: LinePartAdd) =>
    request<Order>(`/projects/${orderId}/lines/${lineId}/parts`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** What each line would take from stock (spec workshop-add-to-order, rule 10). */
  suggestStock: (items: StockSuggestItem[]) =>
    request<{ items: StockSuggestion[] }>('/stock/suggest', { method: 'POST', body: JSON.stringify({ items }) }),
  /** What each line of the order can assemble, receive and issue now. */
  getFulfilment: (orderId: number) => request<FulfilmentState>(`/projects/${orderId}/fulfilment`),
  /** One batch of the issue dialog; a refusal is the server's sentence and nothing is written. */
  shippingBoxes: () => request<ShippingBox[]>('/stock-issues/packing/boxes'),
  saveShippingBoxes: (sizes: BoxSize[]) => request<BoxSize[]>('/stock-issues/packing/boxes', {
    method: 'PUT', body: JSON.stringify(sizes),
  }),
  fulfilOrder: (orderId: number, body: FulfilmentBody) =>
    request<FulfilmentResult>(`/projects/${orderId}/fulfilment`, { method: 'POST', body: JSON.stringify(body) }),
  getStockOffers: (orderId: number) => request<StockOffer[]>(`/projects/${orderId}/stock-offers`),
  takeStock: (orderId: number, body: TakeStockBody = {}) =>
    request<TakeStockResult>(`/projects/${orderId}/take-stock`, { method: 'POST', body: JSON.stringify(body) }),
  getDispatchNotes: (params: DispatchNotesParams) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
    });
    return request<StockIssuePage>(`/stock-issues/?${search}`);
  },
  getDispatchNote: (id: number) => request<DispatchNote>(`/stock-issues/${id}`),
  /** Several positions and loose parts to a customer — one dispatch note, all rows or none. */
  createManualIssue: (body: ManualIssueBody) =>
    request<ManualIssueCreated>('/stock-issues/', { method: 'POST', body: JSON.stringify(body) }),
  /** Rows written off for good under one act — all of them or none. */
  createWriteOff: (body: WriteOffBody) =>
    request<WriteOffCreated>('/stock/write-offs', { method: 'POST', body: JSON.stringify(body) }),
  getWriteOffs: (params: WriteOffsParams) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
    });
    return request<WriteOffPage>(`/stock/write-offs?${search}`);
  },
  getWriteOff: (id: number) => request<WriteOff>(`/stock/write-offs/${id}`),
  /** What the write-off and issue dialogs may pick, paged by product. */
  getStockPickable: (params: { purpose: StockPickPurpose; q?: string; page?: number; per_page?: number }) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
    });
    return request<PickablePage>(`/stock/pickable?${search}`);
  },
  updateStockIssue: (id: number, body: StockIssueUpdate) =>
    request<StockIssueRow>(`/stock-issues/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  /** Many lines in one transaction; a refused line refuses the batch. */
  addOrderLines: (orderId: number, lines: BatchLine[]) =>
    request<BatchLinesResult>(`/projects/${orderId}/lines/batch`, { method: 'POST', body: JSON.stringify({ lines }) }),
  getProductParts: (params: ProductPartsParams) => {
    const qs = new URLSearchParams();
    if (params.model) qs.set('model', params.model);
    return request<ProductPartsPage>(`/products/parts?${pagedSearchParams(qs, params)}`);
  },
  updateOrderLine: (orderId: number, lineId: number, data: ProjectLineUpdate) =>
    request<Order>(`/projects/${orderId}/lines/${lineId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  getPlateFit: (orderId: number, lineId: number, data: { around: number; plate_ids?: number[]; steps: number; replace_pending?: boolean; extended_search?: boolean }) =>
    request<PlateFitResponse>(`/projects/${orderId}/lines/${lineId}/plate-fit`, { method: 'POST', body: JSON.stringify(data) }),
  deleteOrderLine: (orderId: number, lineId: number) =>
    request<Order>(`/projects/${orderId}/lines/${lineId}`, { method: 'DELETE' }),
  updateOrderProcurement: (orderId: number, partId: number, quantityAcquired: number, partIdentity?: string) =>
    request<Order>(`/projects/${orderId}/procurement/${partId}`, {
      method: 'PATCH',
      body: JSON.stringify({ quantity_acquired: quantityAcquired, part_identity: partIdentity }),
    }),
  /** `lineId` omitted binds the prints to the order without a line — the
   *  server then files them under `other_archive_ids`. The null is explicit so
   *  "no line chosen" cannot be read as "field forgotten". */
  addArchivesToOrder: (orderId: number, archiveIds: number[], lineId?: number | null) =>
    request<{ message: string }>(`/projects/${orderId}/add-archives`, {
      method: 'POST',
      body: JSON.stringify({ archive_ids: archiveIds, project_line_id: lineId ?? null }),
    }),

  /** What to print next for every line of the order. Computed on every read,
   *  never cached server-side: a second call after enqueuing plans that much
   *  less. */
  /**
   * Move this order's overprint onto its products' shelves (pass 8, Decision 2).
   *
   * Never automatic, and pressing it twice moves only what has appeared since —
   * so `nothing_to_bank` is a SUCCESS, not an error, and reads "the surplus was
   * already banked".
   */
  bankOrderSurplus: (orderId: number) =>
    request<BankSurplusResponse>(`/projects/${orderId}/bank-surplus`, { method: 'POST' }),

  getOrderPrintOptions: (id: number) => request<OrderPrintOptionsResponse>(`/projects/${id}/print-options`),
  setOrderPrintOptions: (id: number, overrides: OrderPrintOptionsResponse['overrides']) =>
    request<OrderPrintOptionsResponse>(`/projects/${id}/print-options`, { method: 'PUT', body: JSON.stringify({ overrides }) }),
  getOrderPlan: (id: number) => request<OrderPlan>(`/projects/${id}/plan`),
  getOrderPrintGroups: (id: number) => request<OrderPrintGroups>(`/projects/${id}/print-groups`),
  getWorkingPlan: (id: number) => request<WorkingPlan>(`/projects/${id}/working-plan`),
  getOrderPrinterResources: (id: number) => request<OrderPrinterResourceState>(`/projects/${id}/printer-resources`),
  updateOrderPrinterResources: (id: number, expected_token: string, resources: OrderPrinterResources) =>
    request<OrderPrinterResourceState>(`/projects/${id}/printer-resources`, { method: 'PUT', body: JSON.stringify({ expected_token, resources }) }),
  previewOrderResourceReplan: (id: number, expected_revision: number) =>
    request<OrderResourceProposal>(`/projects/${id}/printer-resources/replan`, { method: 'POST', body: JSON.stringify({ expected_revision }) }),
  applyOrderResourceReplan: (id: number, proposal: OrderResourceProposal) =>
    request<{ working_plan: WorkingPlan; removed_printer_ids: number[]; removed_auto_ids: number[] }>(`/projects/${id}/printer-resources/replan`, {
      method: 'POST', body: JSON.stringify({ apply: true, expected_revision: proposal.expected_revision,
        inputs_token: proposal.inputs_token, proposal_token: proposal.proposal_token, proposal_entries: proposal.entries }),
    }),
  getOrderPartRecount: (id: number, lineId: number) => request<OrderPartRecount>(`/projects/${id}/lines/${lineId}/recount`),
  recountOrderParts: (id: number, lineId: number, data: { expected_token: string; whole_box?: boolean; reason: string; parts: { part_id: number; actual: number }[] }) =>
    request<OrderPartRecount>(`/projects/${id}/lines/${lineId}/recount`, { method: 'POST', body: JSON.stringify(data) }),
  writeWorkingPlan: (id: number, body: { expected_revision: number; inputs_token?: string; entries: WorkingEntry[] }) =>
    request<WorkingPlan>(`/projects/${id}/working-plan`, { method: 'PUT', body: JSON.stringify(body) }),
  actWorkingPlan: (id: number, action: 'save' | 'discard', state: WorkingPlan) =>
    request<WorkingPlan>(`/projects/${id}/working-plan/${action}`, { method: 'POST', body: JSON.stringify({
      expected_revision: state.revision, expected_saved_revision: state.saved_revision,
      expected_epoch: state.epoch, inputs_token: state.inputs_token,
    }) }),
  replanWorkingPlan: (id: number, body: { expected_revision: number; kind: 'remainder' | 'rebuild'; inputs_token?: string; apply?: boolean; proposal_token?: string; proposal_entries?: WorkingEntry[] }) =>
    request<PlanProposal | WorkingPlan>(`/projects/${id}/working-plan/replan`, { method: 'POST', body: JSON.stringify(body) }),
  registerPlanSubmission: (id: number, body: { operation_id: string; expected_revision: number; parts: { entry_id: string; count: number }[] }) =>
    request<PlanSubmission>(`/projects/${id}/working-plan/submissions`, { method: 'POST', body: JSON.stringify(body) }),
  getPlanSubmission: (id: number, operation: string) => request<PlanSubmission>(`/projects/${id}/working-plan/submissions/${operation}`),
  cancelPlanSubmission: (id: number, operation: string, reason: string) =>
    request<PlanSubmission>(`/projects/${id}/working-plan/submissions/${operation}/cancel-unpublished`, { method: 'POST', body: JSON.stringify({ reason }) }),
  actPlanSubmission: (id: number, operation: string, action: 'execute' | 'cancel') =>
    request<PlanSubmission>(`/projects/${id}/working-plan/submissions/${operation}/${action}`, { method: 'POST' }),
  previewOrderDraft: (id: number, body: DraftPreviewRequest, signal?: AbortSignal) =>
    request<DraftPreview>(`/projects/${id}/plan/forecast-preview`, { method: 'POST', body: JSON.stringify(body), signal }),
  previewDraftFilament: (id: number, body: DraftPreviewRequest, signal?: AbortSignal) =>
    request<OrderNeeds>(`/projects/${id}/plan/filament-preview`, { method: 'POST', body: JSON.stringify(body), signal }),
  enqueueOrderPlan: (id: number, body: PlanEnqueueRequest) =>
    request<PlanEnqueueResponse>(`/projects/${id}/plan/enqueue`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  rebalanceOrderLine: (orderId: number, lineId: number) =>
    request<RebalanceResult>(`/projects/${orderId}/lines/${lineId}/rebalance`, { method: 'POST' }),
  /**
   * The ETA of a page of orders.
   *
   * ⚠️ **Chunked by 200, because the endpoint refuses more.** A list of every
   * order in the farm is a normal thing to render, and a 400 there is not a
   * "no estimate" — it blanks the whole column. The farm header is the same
   * snapshot in every chunk, so the first one's is kept.
   */
  getOrdersForecast: async (ids: number[]): Promise<ForecastBatch> => {
    const chunks: number[][] = [];
    for (let i = 0; i < ids.length; i += 200) chunks.push(ids.slice(i, i + 200));
    if (chunks.length === 0) chunks.push([]);
    const pages = await Promise.all(
      chunks.map((chunk) => request<ForecastBatch>(`/projects/forecast?ids=${chunk.join(',')}`)),
    );
    return { farm: pages[0].farm, orders: pages.flatMap((p) => p.orders) };
  },
  getOrderForecast: (id: number) => request<OrderForecastDetail>(`/projects/${id}/forecast`),
  getOrderFilament: (id: number) => request<OrderNeeds>(`/projects/${id}/filament`),
  getOrdersFilament: () => request<FarmNeeds>('/projects/filament'),

  // Customers
  getCustomers: () => request<Customer[]>('/customers/'),
  /** The products a stock dialog may pick, with their options (WS-13 E13 STK-10). */
  getStockCatalog: () => request<StockCatalogProduct[]>('/stock/catalog'),
  /** One product a stock dialog was opened for — a one-off too; null when it is gone. */
  getStockProduct: async (productId: number) =>
    (await request<StockCatalogProduct[]>(`/stock/catalog?product_id=${productId}`))[0] ?? null,
  /** Every customer as a picker names it — readable by whoever names a customer on an order or
   *  an issue, not only the directory's readers (WS-13 E13 R12). */
  getCustomerOptions: () => request<CustomerOption[]>('/customers/options'),
  /** A customer's contacts as an order form picks one: name and role, no phone or address. */
  getContactOptions: (customerId: number) => request<ContactOption[]>(`/customers/${customerId}/contact-options`),
  searchCustomerRecipients: (customerId: number, q: string) =>
    request<RecipientChoice[]>(`/customers/${customerId}/recipients?${new URLSearchParams({ q })}`),
  getContactPlan: (customerId: number, recipient: FulfilmentRecipient) => {
    const params = new URLSearchParams();
    for (const key of ['name', 'phone', 'delivery_method', 'delivery_details'] as const) {
      const value = recipient[key];
      if (value) params.set(key, value);
    }
    if (recipient.contact_id != null) params.set('contact_id', String(recipient.contact_id));
    return request<ContactPlan>(`/customers/${customerId}/contact-plan?${params}`);
  },
  /** The customers page's list — the only caller that sends `page`. */
  getCustomersPaged: (params: PagedListParams & { with_active?: boolean; kind?: CustomerKind }) => {
    const qs = new URLSearchParams();
    if (params.with_active) qs.set('with_active', 'true');
    if (params.kind) qs.set('kind', params.kind);
    return request<CustomerListPage>(`/customers/?${pagedSearchParams(qs, params)}`);
  },
  /** The customers page's tiles — the whole farm, whatever the list is searched for. */
  getCustomersSummary: () => request<CustomersSummary>('/customers/summary'),
  getCustomer: (id: number) => request<Customer>(`/customers/${id}`),
  createCustomer: (data: CustomerCreate) =>
    request<Customer>('/customers/', { method: 'POST', body: JSON.stringify(data) }),
  updateCustomer: (id: number, data: CustomerUpdate) =>
    request<Customer>(`/customers/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteCustomer: (id: number) =>
    request<{ message: string }>(`/customers/${id}`, { method: 'DELETE' }),

  // Delivery methods — the reference a customer's contacts pick from
  getDeliveryMethods: () => request<DeliveryMethod[]>('/delivery-methods/'),
  createDeliveryMethod: (name: string) =>
    request<DeliveryMethod>('/delivery-methods/', { method: 'POST', body: JSON.stringify({ name }) }),
  renameDeliveryMethod: (id: number, name: string) =>
    request<DeliveryMethod>(`/delivery-methods/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  reorderDeliveryMethods: (ids: number[]) =>
    request<DeliveryMethod[]>('/delivery-methods/order', { method: 'PUT', body: JSON.stringify({ ids }) }),
  deleteDeliveryMethod: (id: number) =>
    request<{ message: string }>(`/delivery-methods/${id}`, { method: 'DELETE' }),

  // Products
  getProducts: (params: ProductListParams = {}) => {
    const qs = new URLSearchParams();
    // `!= null`, not truthiness: `active=false` is a filter, not an absence.
    if (params.active != null) qs.set('active', String(params.active));
    if (params.q) qs.set('q', params.q);
    if (params.include_adhoc) qs.set('include_adhoc', 'true');
    return request<ProductListItem[]>(`/products/?${qs}`);
  },
  /** The catalog page's list — the only caller that sends `page`. */
  getProductsPaged: (params: Omit<ProductListParams, 'q'> & ProductCatalogFilters & PagedListParams) => {
    const qs = new URLSearchParams();
    if (params.active != null) qs.set('active', String(params.active));
    if (params.include_adhoc) qs.set('include_adhoc', 'true');
    for (const key of ['category', 'material', 'color', 'model', 'status'] as const) {
      const value = params[key];
      if (value) qs.set(key, value);
    }
    if (params.in_stock) qs.set('in_stock', 'true');
    if (params.stock) qs.set('stock', params.stock);
    if (params.sliced != null) qs.set('sliced', String(params.sliced));
    return request<ProductListPage>(`/products/?${pagedSearchParams(qs, params)}`);
  },
  getProductFacets: () => request<ProductFacets>('/products/facets'),

  // The product category directory
  getProductCategories: () => request<ProductCategory[]>('/product-categories/'),
  createProductCategory: (name: string) =>
    request<ProductCategory>('/product-categories/', { method: 'POST', body: JSON.stringify({ name }) }),
  renameProductCategory: (id: number, name: string) =>
    request<ProductCategory>(`/product-categories/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) }),
  deleteProductCategory: (id: number) =>
    request<{ message: string; uncategorized: number }>(`/product-categories/${id}`, { method: 'DELETE' }),
  getProduct: (id: number) => request<Product>(`/products/${id}`),
  createProduct: (data: ProductCreate) =>
    request<Product>('/products/', { method: 'POST', body: JSON.stringify(data) }),
  createProductFromFile: (libraryFileId: number) =>
    request<ProductFromFileResponse>(`/products/from-file/${libraryFileId}`, { method: 'POST' }),
  updateProduct: (id: number, data: ProductUpdate) =>
    request<Product>(`/products/${id}`, { method: 'PATCH', body: JSON.stringify(data) }),
  /** «Got it»: the mark that a new file version changed the product's parts goes. */
  clearProductVersionNotice: (id: number) => request<void>(`/products/${id}/version-notice`, { method: 'DELETE' }),
  deleteProduct: (id: number) =>
    request<{ message: string }>(`/products/${id}`, { method: 'DELETE' }),
  duplicateProduct: (id: number, name?: string) =>
    request<Product>(`/products/${id}/duplicate`, {
      method: 'POST',
      body: JSON.stringify({ name: name ?? null }),
    }),
  /** The product's free stock: the shelf, how many kits it makes, and the
   *  ledger that got it there (newest first, capped by `limit`). */
  getProductStock: (id: number, limit: number = STOCK_MOVEMENT_LIMIT) =>
    request<ProductStock>(`/products/${id}/stock?limit=${limit}`),
  /** Whole kits of one configuration the shelf can make. */
  getConfigurationKits: (id: number, config: KitsConfiguration) => {
    const search = new URLSearchParams();
    if (config.options?.length) search.set('options', config.options.join(','));
    const counts = Object.entries(config.counts ?? {}).map(([pid, qty]) => `${pid}:${qty}`);
    if (counts.length) search.set('counts', counts.join(','));
    const qs = search.toString();
    return request<{ kits_available: number }>(`/products/${id}/kits${qs ? `?${qs}` : ''}`);
  },
  /** One page of the combinations of the product's variant options, each available or with
   *  its reasons (spec product-part-variant-combinations, п. 17); `pageSize` ≤ 500. `state`
   *  keeps one kind — the server filters, counts both kinds and pages. */
  getProductCombinations: (productId: number, page: number, pageSize: number, state: CombinationsState) =>
    request<ProductCombinationsPage>(
      `/products/${productId}/combinations?page=${page}&page_size=${pageSize}&state=${state}`,
    ),
  /** Is this choice (`group_id → option_id`; a group left out takes its standard) available,
   *  and how each value of each group would leave it (п. 18). Writes nothing. */
  describeCombination: (productId: number, choices: Record<number, number>) =>
    request<CombinationState>(`/products/${productId}/combination`, {
      method: 'POST',
      body: JSON.stringify({ choices }),
    }),
  /** A hand correction. 409 when it would take a balance below zero, 422 for a
   *  part that holds no stock — the server's own sentence is in `detail`, which
   *  is what `ApiError.message` carries. */
  adjustProductStock: (id: number, data: StockAdjust) =>
    request<StockMovement>(`/products/${id}/stock/adjust`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  /** The Stock tab's list — one page of the products with a shelf, their kits,
   *  balances and the active orders holding their kits, sorted and filtered on
   *  the server. */
  getStockPaged: (params: StockListParams) => {
    const qs = new URLSearchParams();
    if (params.with_stock === false) qs.set('with_stock', 'false');
    return request<StockListPage>(`/stock?${pagedSearchParams(qs, params)}`);
  },
  /** The Stock tab's tiles — the whole shelf, whatever the list is filtered by. */
  getStockFigures: () => request<StockFigures>('/stock/figures'),
  // Finished goods (spec workshop-finished-goods, rules 16–22).
  getStockItems: (params: StockItemsParams) => {
    const qs = new URLSearchParams();
    if (params.mode) qs.set('mode', params.mode);
    if (params.product_id != null) qs.set('product_id', String(params.product_id));
    return request<StockItemsPage>(`/stock/items?${pagedSearchParams(qs, params)}`);
  },
  getStockItemsSummary: () => request<StockItemsSummary>('/stock/items/summary'),
  getStockItem: (id: number) => request<StockItemDetail>(`/stock/items/${id}`),
  /** A product and its chosen options → the position (or none yet) and what the shelf can assemble. */
  lookupStockItem: (productId: number, options: number[] = []) => {
    const qs = new URLSearchParams({ product_id: String(productId) });
    if (options.length) qs.set('options', options.join(','));
    return request<StockLookup>(`/stock/items/lookup?${qs.toString()}`);
  },
  /** One movement; the refusal is the server's own sentence in `ApiError.message`. */
  moveStock: (body: StockMoveBody) =>
    request<StockMoveResult>('/stock/moves', { method: 'POST', body: JSON.stringify(body) }),
  assembleStock: (body: StockAssembleBody) =>
    request<StockItem>('/stock/assemble', { method: 'POST', body: JSON.stringify(body) }),
  updateStockItem: (id: number, body: StockItemParamsBody) =>
    request<StockItem>(`/stock/items/${id}`, { method: 'PATCH', body: JSON.stringify(body) }),
  /** One keyset page of both ledgers, newest first. */
  getStockJournal: (params: StockJournalParams = {}) => {
    const qs = new URLSearchParams();
    if (params.book && params.book !== 'both') qs.set('book', params.book);
    if (params.product_id != null) qs.set('product_id', String(params.product_id));
    if (params.item_id != null) qs.set('item_id', String(params.item_id));
    if (params.kind) qs.set('kind', params.kind);
    if (params.page != null) {
      // WS-13 E1 ST1: numbered pages — the cursor and its limit are not sent.
      qs.set('page', String(params.page));
      if (params.per_page != null) qs.set('per_page', String(params.per_page));
      if (params.sort_by) qs.set('sort_by', params.sort_by);
    } else {
      if (params.cursor) qs.set('cursor', params.cursor);
      qs.set('limit', String(params.limit ?? STOCK_JOURNAL_PAGE));
    }
    return request<StockJournalPage>(`/stock/journal?${qs.toString()}`);
  },
  /** The journal's product filter: products the chosen books moved (WS-13 E1 ST2). */
  getStockJournalProducts: (book: StockJournalBook = 'both') =>
    request<StockJournalProduct[]>(`/stock/journal/products?book=${book}`),

  getProductPlates: (id: number) => request<PlateRecipe[]>(`/products/${id}/plates`),
  /** Every printed part's sources — the composition tab (WS-13 E1 PS6). */
  getProductSources: (id: number) => request<ProductSources>(`/products/${id}/sources`),
  /** Every linked file with its plates, and the linked folders — the files tab (PS7, WS-13 E9 A03). */
  getProductFileGroups: (id: number) => request<ProductFileGroups>(`/products/${id}/files`),
  /** One standard unit from scratch, in whole plates (ES). */
  getProductEstimate: (id: number) => request<ProductEstimate>(`/products/${id}/estimate`),
  createProductPart: (productId: number, data: ProductPartCreate) =>
    request<ProductPart>(`/products/${productId}/parts`, {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateProductPart: (productId: number, partId: number, data: ProductPartUpdate) =>
    request<ProductPart>(`/products/${productId}/parts/${partId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  /** `removeFromOrders` – every line of an active order that wants the part takes 0 of it
   *  first (spec part-delete-removes-from-orders). */
  deleteProductPart: (productId: number, partId: number, removeFromOrders = false) =>
    request<{ message: string }>(
      `/products/${productId}/parts/${partId}${removeFromOrders ? '?remove_from_orders=true' : ''}`,
      { method: 'DELETE' },
    ),
  /** The active orders that still want the part – what its delete dialog names. */
  getProductPartOrders: (productId: number, partId: number) =>
    request<PartOrders>(`/products/${productId}/parts/${partId}/orders`),
  // Variants (spec workshop-product-variants, rule 18) — every call answers the product.
  /** The whole draft in one transaction, against the revision the page read (WS-13 E1
   *  VR4–VR9); a refusal is `{error, message}` — `variants_changed`, `option_moved`, … */
  applyProductVariants: (productId: number, data: VariantsApply) =>
    request<Product>(`/products/${productId}/variants`, { method: 'PUT', body: JSON.stringify(data) }),
  createVariantGroup: (productId: number, data: VariantGroupCreate) =>
    request<Product>(`/products/${productId}/variant-groups`, { method: 'POST', body: JSON.stringify(data) }),
  updateVariantGroup: (productId: number, groupId: number, data: VariantGroupUpdate) =>
    request<Product>(`/products/${productId}/variant-groups/${groupId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteVariantGroup: (productId: number, groupId: number) =>
    request<Product>(`/products/${productId}/variant-groups/${groupId}`, { method: 'DELETE' }),
  createVariantOption: (productId: number, groupId: number, name: string) =>
    request<Product>(`/products/${productId}/variant-groups/${groupId}/options`, {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  updateVariantOption: (productId: number, groupId: number, optionId: number, data: VariantOptionUpdate) =>
    request<Product>(`/products/${productId}/variant-groups/${groupId}/options/${optionId}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteVariantOption: (productId: number, groupId: number, optionId: number) =>
    request<Product>(`/products/${productId}/variant-groups/${groupId}/options/${optionId}`, {
      method: 'DELETE',
    }),
  // SKUs of combinations (spec workshop-variant-skus) — every call answers the product.
  createProductSku: (productId: number, data: ProductSkuWrite) =>
    request<Product>(`/products/${productId}/skus`, { method: 'POST', body: JSON.stringify(data) }),
  updateProductSku: (productId: number, skuId: number, data: Partial<ProductSkuWrite>) =>
    request<Product>(`/products/${productId}/skus/${skuId}`, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteProductSku: (productId: number, skuId: number) =>
    request<Product>(`/products/${productId}/skus/${skuId}`, { method: 'DELETE' }),
  /** What becomes of both products if `sourceId` goes into the other; writes nothing. */
  previewProductMerge: (productId: number, sourceId: number, answers: Partial<MergeAnswers>) =>
    request<ProductMergePreview>(`/products/${productId}/merge/preview`, {
      method: 'POST',
      body: JSON.stringify({ source_id: sourceId, answers }),
    }),
  /** `answers` and `revision` are of the preview the person has seen. Answers the product that stays. */
  mergeProducts: (productId: number, data: { source_id: number; answers: Partial<MergeAnswers>; revision: string }) =>
    request<Product>(`/products/${productId}/merge`, { method: 'POST', body: JSON.stringify(data) }),
  mergeProductPart: (productId: number, targetPartId: number, sourcePartId: number) =>
    request<ProductPart>(`/products/${productId}/parts/${targetPartId}/merge`, {
      method: 'POST',
      body: JSON.stringify({ source_part_id: sourcePartId }),
    }),
  addProductPartAlias: (productId: number, partId: number, nameKey: string) =>
    request<ProductPart>(`/products/${productId}/parts/${partId}/aliases`, {
      method: 'POST',
      body: JSON.stringify({ name_key: nameKey }),
    }),
  /** The key travels in the query string, not a body — DELETE with a payload
   *  is not carried reliably by every proxy in front of this app. */
  removeProductPartAlias: (productId: number, partId: number, nameKey: string) =>
    request<ProductPart>(
      `/products/${productId}/parts/${partId}/aliases?name_key=${encodeURIComponent(nameKey)}`,
      { method: 'DELETE' },
    ),
  /** Replaces the whole set of directly-linked files. `[]` unlinks them all. */
  setProductFiles: (productId: number, libraryFileIds: number[]) =>
    request<Product>(`/products/${productId}/files`, {
      method: 'PUT',
      body: JSON.stringify({ library_file_ids: libraryFileIds }),
    }),
  unlinkProductFile: (productId: number, fileId: number) =>
    request<Product>(`/products/${productId}/files/${fileId}`, { method: 'DELETE' }),
  setProductFolders: (productId: number, libraryFolderIds: number[]) =>
    request<Product>(`/products/${productId}/folders`, {
      method: 'PUT',
      body: JSON.stringify({ library_folder_ids: libraryFolderIds }),
    }),
  unlinkProductFolder: (productId: number, folderId: number) =>
    request<Product>(`/products/${productId}/folders/${folderId}`, { method: 'DELETE' }),
  getFoldersByProduct: (productId: number) =>
    request<LibraryFolder[]>(`/library/folders/by-product/${productId}`),

  // ---- Product attachments, cover and card (pass 4) ----
  getProductAttachments: (productId: number) =>
    request<ProductAttachment[]>(`/products/${productId}/attachments`),
  /** The category travels as a form field beside the file: it decides which
   *  extension allowlist the server checks, which is the only thing standing
   *  between this route and an executable in the attachments directory. */
  uploadProductAttachment: (productId: number, file: File, category: AttachmentCategory) => {
    const formData = new FormData();
    formData.append('file', file);
    formData.append('category', category);
    return sendForm<ProductAttachment>(`/products/${productId}/attachments`, formData);
  },
  /** Bearer-authenticated download — fetch it and save the blob; an `<a href>`
   *  cannot carry the token and would 401 into a file that looks corrupt. */
  getProductAttachmentUrl: (productId: number, filename: string) =>
    `${API_BASE}/products/${productId}/attachments/${encodeURIComponent(filename)}`,
  /** A product document's bytes, for the viewer and the download (WS-13 E9 G02, R07) — the
   *  same authorised fetch as an order attachment, on the existing route. */
  getProductAttachment: (productId: number, filename: string): Promise<Blob> =>
    fetchAuthorizedBlob(`${API_BASE}/products/${productId}/attachments/${encodeURIComponent(filename)}`),
  /** ⚠️ The segment is `attachment-image`, NOT `attachments/…/image`. It is a
   *  unique path so `main.py`'s whitelist can let an `<img>` request REACH the
   *  route's own media-token gate without also opening the bearer-only
   *  download that lives under `/attachments/`. */
  getProductAttachmentImageUrl: (productId: number, filename: string) =>
    withMediaToken(`${API_BASE}/products/${productId}/attachment-image/${encodeURIComponent(filename)}`),
  deleteProductAttachment: (productId: number, filename: string) =>
    request<ProductAttachment[]>(`/products/${productId}/attachments/${encodeURIComponent(filename)}`, {
      method: 'DELETE',
    }),
  /** Rewrites ONE category's order; the others keep theirs. */
  reorderProductAttachments: (productId: number, category: AttachmentCategory, filenames: string[]) =>
    request<ProductAttachment[]>(`/products/${productId}/attachments/order`, {
      method: 'PATCH',
      body: JSON.stringify({ category, filenames }),
    }),
  /** Picks a picture that is already in the gallery as the explicit cover. */
  setProductCover: (productId: number, filename: string) =>
    request<{ status: string; filename: string }>(`/products/${productId}/cover-image`, {
      method: 'PUT',
      body: JSON.stringify({ filename }),
    }),
  /** Uploads a DEDICATED cover — stored beside the gallery and deliberately not
   *  listed in it. Same route as the pick; the server branches on the body. */
  uploadProductCover: (productId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<{ status: string; filename: string; size: number }>(
      `/products/${productId}/cover-image`,
      formData,
      'PUT',
    );
  },
  /** A part's picture (spec part-thumbnails §11.1). `v` and `size` go INTO the address, before the
   *  token `withMediaToken` stamps: with the current `v` the server lets the browser keep it. */
  partImageUrl: (partId: number, v: string | null, size: PartImageSize = 'sm') =>
    withMediaToken(`${API_BASE}/product-parts/${partId}/image${partImageQuery(v, size)}`),
  /** One object of a plate the product links — the editor's gallery, the unassigned chips. */
  partInstanceImageUrl: (
    productId: number,
    libraryFileId: number,
    plateIndex: number,
    identifyId: number,
    v: string | null,
    size: PartImageSize = 'sm',
  ) =>
    withMediaToken(
      `${API_BASE}/products/${productId}/files/${libraryFileId}/plates/${plateIndex}/objects/${identifyId}/image${partImageQuery(v, size)}`,
    ),
  getPartImageCandidates: (partId: number) =>
    request<PartImageCandidate[]>(`/product-parts/${partId}/image-candidates`),
  /** The pictures of up to 200 parts at once — only through `utils/partImageBatch.ts`, which cuts and shares the batch. */
  getPartImageMeta: (partIds: readonly number[], signal?: AbortSignal) => {
    const query = new URLSearchParams();
    for (const id of partIds) query.append('part_ids', String(id));
    return request<PartImageMeta[]>(`/product-parts/images?${query}`, { signal });
  },
  setPartImage: (
    partId: number,
    body: { source: 'auto' } | { source: 'instance'; instance: PartImageInstanceKey },
  ) => request<ProductPart>(`/product-parts/${partId}/image`, { method: 'PUT', body: JSON.stringify(body) }),
  uploadPartPhoto: (partId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<ProductPart>(`/product-parts/${partId}/image/photo`, formData);
  },
  deletePartPhoto: (partId: number) =>
    request<ProductPart>(`/product-parts/${partId}/image/photo`, { method: 'DELETE' }),
  rerenderPartImages: (productId: number, full = false) =>
    request<{ queued: number }>(`/products/${productId}/part-images/rerender`, {
      method: 'POST',
      body: JSON.stringify({ full }),
    }),
  /** `version` — the product page's cache-buster (the owner's F6, WS-13 E9): a cover set
   *  there shows at once. It goes INTO the address, before the token `withMediaToken`
   *  stamps; every other renderer passes none and keeps the bare, revalidated address. */
  getProductCoverImageUrl: (productId: number, version?: string) =>
    withMediaToken(`${API_BASE}/products/${productId}/cover-image${version ? `?v=${encodeURIComponent(version)}` : ''}`),
  /** Clears the explicit choice; the first-picture default resumes. */
  deleteProductCover: (productId: number) =>
    request<{ status: string }>(`/products/${productId}/cover-image`, { method: 'DELETE' }),
  /** Fills the product's BLANK card fields from a linked file again and
   *  replaces that file's `3mf` attachments. Never overwrites a value somebody
   *  typed — the notes say what was left alone. */
  rereadProductCard: (productId: number, fileId: number) =>
    request<RereadResponse>(`/products/${productId}/card/reread?file_id=${fileId}`, { method: 'POST' }),
  /** The orders this plate could be filed under, ranked; `[]` is ordinary and
   *  means no open order wants it. `plateIndex` is the SLICER plate index —
   *  the same number the queue row carries as `plate_id` — and `0` asks about
   *  the whole file. */
  getOrderCandidates: (fileId: number, plateIndex: number) =>
    request<OrderCandidate[]>(`/library/files/${fileId}/order-candidates?plate_index=${plateIndex}`),
  previewPartsOfFiles: (fileIds: number[]) =>
    request<PartsPreview>('/library/files/parts-preview', { method: 'POST', body: JSON.stringify({ file_ids: fileIds }) }),
  createOrderFromFiles: (body: OrderFromFilesRequest) =>
    request<Order>('/projects/from-files', { method: 'POST', body: JSON.stringify(body) }),
  getLibraryFileCard: (fileId: number) => request<CardData>(`/library/files/${fileId}/card`),
  /**
   * The whole product as a ZIP, saved through the blob dance.
   *
   * The route is behind `PROJECTS_READ` and this app authenticates with a
   * bearer token, which an `<a href>` cannot carry — the link would 401 and the
   * browser would save the error body under the operator's filename.
   *
   * The name comes off `Content-Disposition`, `filename*=UTF-8''…` first: the
   * product name is the operator's and is routinely not ASCII, and the ASCII
   * `filename=` beside it is the server's transliterated fallback.
   */
  downloadProductExport: async (productId: number): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const response = await fetch(`${API_BASE}/products/${productId}/export`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new ApiError(formatErrorDetail(error.detail, response.status), response.status);
    }
    const name =
      parseContentDispositionFilename(response.headers.get('Content-Disposition')) || `product_${productId}.zip`;
    const url = window.URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    window.URL.revokeObjectURL(url);
  },
  /** ⚠️ `folder_id` is a DESTINATION for files nobody already has, not a link:
   *  the server never joins that folder to the product, because "every file in
   *  here belongs to this product" is not what an operator said by importing
   *  into their Downloads folder. Omitted entirely when nothing was picked —
   *  the server then reuses or makes a root folder named after the product. */
  importProduct: (file: File, folderId?: number | null) => {
    const formData = new FormData();
    formData.append('file', file);
    if (folderId != null) formData.append('folder_id', String(folderId));
    return sendForm<ProductImportResponse>('/products/import', formData);
  },

  // Project Attachments
  uploadProjectAttachment: async (projectId: number, file: File): Promise<{
    status: string;
    filename: string;
    original_name: string;
    attachments: ProjectAttachment[];
  }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/projects/${projectId}/attachments`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  getProjectAttachmentUrl: (projectId: number, filename: string) =>
    `${API_BASE}/projects/${projectId}/attachments/${encodeURIComponent(filename)}`,
  /** An order attachment's bytes, for the viewer and the download (WS-13 E4 G04) — `fetchAuthorizedBlob`. */
  getProjectAttachment: (projectId: number, filename: string): Promise<Blob> =>
    fetchAuthorizedBlob(`${API_BASE}/projects/${projectId}/attachments/${encodeURIComponent(filename)}`),
  deleteProjectAttachment: (projectId: number, filename: string) =>
    request<{ status: string; message: string; attachments: ProjectAttachment[] | null }>(
      `/projects/${projectId}/attachments/${encodeURIComponent(filename)}`,
      { method: 'DELETE' }
    ),

  // B.2 (#1155) — Project cover image. The GET URL is consumed by an
  // <img src> tag, so it threads through withMediaToken() to satisfy the
  // route's media-token gate (<img> tags can't send Authorization headers).
  uploadProjectCoverImage: async (projectId: number, file: File): Promise<{
    status: string;
    filename: string;
    size: number;
  }> => {
    const formData = new FormData();
    formData.append('file', file);
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/projects/${projectId}/cover-image`, {
      method: 'POST',
      headers,
      body: formData,
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    return response.json();
  },
  getProjectCoverImageUrl: (projectId: number) =>
    withMediaToken(`${API_BASE}/projects/${projectId}/cover-image`),
  deleteProjectCoverImage: (projectId: number) =>
    request<{ status: string }>(`/projects/${projectId}/cover-image`, { method: 'DELETE' }),

  // Timeline
  getProjectTimeline: (projectId: number, limit = 50) =>
    request<TimelineEvent[]>(`/projects/${projectId}/timeline?limit=${limit}`),

  // API Keys
  getAPIKeys: () => request<APIKey[]>('/api-keys/'),
  getCredentialRolloutStatus: () => request<CredentialRolloutStatus>('/api-keys/rollout'),
  createAPIKey: (data: APIKeyCreate) =>
    request<APIKeyCreateResponse>('/api-keys/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateAPIKey: (id: number, data: APIKeyUpdate) =>
    request<APIKey>(`/api-keys/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(data),
    }),
  deleteAPIKey: (id: number) =>
    request<{ message: string }>(`/api-keys/${id}`, { method: 'DELETE' }),

  // Long-lived camera-stream tokens (#1108)
  getLongLivedTokens: (userId?: number) =>
    request<LongLivedToken[]>(`/auth/tokens${userId !== undefined ? `?user_id=${userId}` : ''}`),
  getAllLongLivedTokens: () => request<LongLivedToken[]>('/auth/tokens/all'),
  createLongLivedToken: (data: LongLivedTokenCreate) =>
    request<LongLivedToken>('/auth/tokens', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  revokeLongLivedToken: (id: number, tokenIdentity: string) =>
    request<void>(`/auth/tokens/${id}?expected_identity=${encodeURIComponent(tokenIdentity)}`, { method: 'DELETE' }),

  removeRetiredLongLivedToken: (id: number, tokenIdentity: string) =>
    request<void>(`/auth/tokens/${id}?expected_identity=${encodeURIComponent(tokenIdentity)}&retired_only=true`, { method: 'DELETE' }),

  // AMS History
  getAMSHistory: (printerId: number, amsId: number, hours = 24) =>
    request<AMSHistoryResponse>(`/ams-history/${printerId}/${amsId}?hours=${hours}`),

  // Printer heater (nozzle / bed / chamber) history
  getPrinterSensorHistory: (printerId: number, hours = 24, kinds?: string[]) => {
    const params = new URLSearchParams({ hours: String(hours) });
    if (kinds && kinds.length > 0) params.set('kinds', kinds.join(','));
    return request<PrinterSensorHistoryResponse>(`/printer-sensor-history/${printerId}?${params.toString()}`);
  },

  // System Info
  getDatabaseHealth: () => request<DbHealth>('/system/database'),
  getSystemInfo: () => request<SystemInfo>('/system/info'),
  getPrintStateIssues: (params: { printer_id?: number; cursor?: string; kind?: PrintStateIssue['kind']; target_id?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.printer_id) query.set('printer_id', String(params.printer_id));
    if (params.cursor) query.set('cursor', params.cursor);
    if (params.kind) query.set('kind', params.kind);
    if (params.target_id !== undefined) query.set('target_id', String(params.target_id));
    return request<PrintStateIssuePage>(`/system/print-state-issues?${query}`);
  },
  getQueueLeftovers: () => request<{ items: QueueLeftover[] }>('/queue/leftovers'),
  retireQueueLeftovers: (data: { item_ids: number[]; orphan_ids: number[] }) =>
    request<QueueLeftoversRetireResult>('/queue/leftovers/retire', { method: 'POST', body: JSON.stringify(data) }),
  previewPrintState: (printerId: number, input: PrintStatePreviewInput) => request<PrintStatePreview>(
    `/system/printers/${printerId}/print-state/preview`, { method: 'POST', body: JSON.stringify(input) }),
  applyPrintState: (printerId: number, previewToken: string) => request<PrintStateAudit>(
    `/system/printers/${printerId}/print-state/apply`, {
      method: 'POST', body: JSON.stringify({ preview_token: previewToken, confirmed: true }),
    }),
  getPrintStateHistory: (printerId: number, before?: string) => request<{ actions: PrintStateAudit[]; next_cursor: string | null }>(
    `/system/printers/${printerId}/print-state/history${before ? `?before=${encodeURIComponent(before)}` : ''}`),
  getSystemHealth: () => request<SystemHealthResult>('/system/health'),
  getStorageUsage: (options?: { refresh?: boolean }) => {
    const params = new URLSearchParams();
    if (options?.refresh) {
      params.set('refresh', 'true');
    }
    const query = params.toString();
    return request<StorageUsageResponse>(`/system/storage-usage${query ? `?${query}` : ''}`);
  },

  // Library (File Manager)
  // Copy an archived print's 3MF into the library. Goes through the same
  // helper as MakerWorld import and slicer output, so the metadata parse,
  // thumbnail, per-plate cache and content-hash dedupe behave identically.
  // ⚠️ `already_in_library` comes back true when the same bytes are already
  // there — the row returned is the existing one, not a second copy.
  saveArchiveToLibrary: (archiveId: number, folderId: number | null) =>
    request<{
      success: boolean;
      file_id: number;
      filename: string;
      folder_id: number | null;
      already_in_library: boolean;
    }>(
      `/archives/${archiveId}/save-to-library${folderId != null ? `?folder_id=${folderId}` : ''}`,
      { method: 'POST' },
    ),

  getLibraryFolders: () => request<LibraryFolderTree[]>('/library/folders'),
  createLibraryFolder: (data: LibraryFolderCreate) =>
    request<LibraryFolder>('/library/folders', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateLibraryFolder: (id: number, data: LibraryFolderUpdate) =>
    request<LibraryFolder>(`/library/folders/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteLibraryFolder: (id: number) =>
    request<{ status: string; message: string }>(`/library/folders/${id}`, { method: 'DELETE' }),
  createExternalFolder: (data: ExternalFolderCreate) =>
    request<LibraryFolder>('/library/folders/external', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  // ⚠️ Answers 202 with a job id, NOT with counts. The counts used to come back
  // here, which meant holding the request open for the whole walk — and that is
  // what held SQLite's write lock until unrelated queries died with
  // `database is locked`. Progress arrives on the socket now.
  scanExternalFolder: (folderId: number) =>
    request<{ job_id: number; status: string }>(`/library/folders/${folderId}/scan`, {
      method: 'POST',
    }),
  getLibraryScanJob: (jobId: number) => request<LibraryScanJob>(`/library/scan-jobs/${jobId}`),

  getLibraryFiles: (
    folderId?: number | null,
    includeRoot = true,
    scope?: 'internal' | 'external',
    tagIds: number[] = [],
    recursive = false,
    /** The product filter — the product's direct files ∪ the files of its
     *  linked folders. */
    productId?: number,
  ) => {
    const params = new URLSearchParams();
    if (folderId !== undefined && folderId !== null) {
      params.set('folder_id', String(folderId));
    }
    if (productId !== undefined) {
      params.set('product_id', String(productId));
    }
    params.set('include_root', String(includeRoot));
    // #1621: scope the top-level view to managed vs external storage.
    if (scope === 'internal') params.set('internal_only', 'true');
    else if (scope === 'external') params.set('external_only', 'true');
    // #1268: cross-cutting user-tag AND filter (repeatable query param).
    for (const tagId of tagIds) params.append('tag_ids', String(tagId));
    // #1268: recursive=true expands the folder_id filter to include every
    // descendant folder. Only meaningful when folder_id is set; ignored
    // server-side otherwise. Off by default so non-search callers keep
    // folder-scoped behavior.
    if (recursive) params.set('recursive', 'true');
    return request<LibraryFileListItem[]>(`/library/files?${params}`);
  },
  // Server-driven variant (task 2, 2026-08-29 server-driven-lists) — the ONLY
  // caller allowed to set `page`, which is what flips GET /library/files from
  // the legacy flat array to the `{items, meta}` envelope (task 1). Carries
  // the full filter/sort/paging surface task 1 added; used exclusively by
  // FileManagerPage. LibraryPickerModal stays on the legacy `getLibraryFiles`
  // above — see the comment at its call site.
  getLibraryFilesPaged: (params: LibraryFileListParams = {}) => {
    const qs = new URLSearchParams();
    if (params.folder_id !== undefined && params.folder_id !== null) {
      qs.set('folder_id', String(params.folder_id));
    }
    if (params.product_id !== undefined) qs.set('product_id', String(params.product_id));
    if (params.include_root !== undefined) qs.set('include_root', String(params.include_root));
    if (params.scope === 'internal') qs.set('internal_only', 'true');
    else if (params.scope === 'external') qs.set('external_only', 'true');
    for (const tagId of params.tag_ids ?? []) qs.append('tag_ids', String(tagId));
    if (params.recursive) qs.set('recursive', 'true');
    if (params.folder_scope) qs.set('folder_scope', 'true');
    if (params.q) qs.set('q', params.q);
    if (params.file_type) qs.set('file_type', params.file_type);
    if (params.unprinted_only) qs.set('unprinted_only', 'true');
    if (params.username) qs.set('username', params.username);
    if (params.sort_by) qs.set('sort_by', params.sort_by);
    // `page` is ALWAYS sent (default 1) — that is the compat switch the
    // backend reads to return the paginated envelope instead of the legacy
    // flat array. `all` skips the LIMIT server-side but still needs `page`
    // present for the same reason (see the route's `paginate = page is not
    // None` branch).
    qs.set('page', String(params.page ?? 1));
    if (params.all) {
      qs.set('all', 'true');
    } else if (params.per_page) {
      qs.set('per_page', String(params.per_page));
    }
    return request<LibraryFileListPage>(`/library/files?${qs}`);
  },
  getLibraryFolderReadme: (folderId: number) =>
    request<FolderReadmeResponse>(`/library/folders/${folderId}/readme`),

  // #1268 — user-authored library tag catalog + assignment.
  getLibraryTags: () => request<LibraryTag[]>('/library/tags'),
  createLibraryTag: (name: string) =>
    request<LibraryTag>('/library/tags', {
      method: 'POST',
      body: JSON.stringify({ name }),
    }),
  updateLibraryTag: (id: number, name: string) =>
    request<LibraryTag>(`/library/tags/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    }),
  deleteLibraryTag: (id: number) =>
    request<void>(`/library/tags/${id}`, { method: 'DELETE' }),
  bulkAssignLibraryTags: (
    fileIds: number[],
    tagIds: number[],
    action: 'add' | 'remove' | 'replace',
  ) =>
    request<LibraryTagBulkAssignResult>('/library/tags/bulk-assign', {
      method: 'POST',
      body: JSON.stringify({ file_ids: fileIds, tag_ids: tagIds, action }),
    }),
  getLibraryFile: (id: number) => request<LibraryFile>(`/library/files/${id}`),
  /** A refusal arrives as an `ApiError` in the interface's language (its `message` the sentence, its `code` any). */
  uploadLibraryFile: (
    file: File,
    folderId?: number | null,
    generateStlThumbnails: boolean = true
  ): Promise<LibraryFileUploadResponse> => {
    const formData = new FormData();
    formData.append('file', file);
    const params = new URLSearchParams();
    if (folderId) params.set('folder_id', String(folderId));
    params.set('generate_stl_thumbnails', String(generateStlThumbnails));
    return sendForm<LibraryFileUploadResponse>(`/library/files?${params}`, formData);
  },
  /** The rows of the target folder under these names that the caller may give a new version. */
  libraryNameCheck: (folderId: number | null, names: string[]) =>
    request<{ matches: Record<string, LibraryNameMatch[]> }>('/library/name-check', {
      method: 'POST',
      body: JSON.stringify({ folder_id: folderId, names }),
    }),
  stageLibraryVersion: (fileId: number, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return sendForm<VersionComparison>(`/library/files/${fileId}/versions/stage`, form);
  },
  stagePreviousLibraryVersion: (fileId: number) =>
    request<VersionComparison>(`/library/files/${fileId}/versions/stage-previous`, { method: 'POST' }),
  commitLibraryVersion: (fileId: number, body: VersionCommitBody) =>
    request<VersionWritten>(`/library/files/${fileId}/versions`, { method: 'POST', body: JSON.stringify(body) }),
  getLibraryVersion: (fileId: number) => request<LibraryVersionState>(`/library/files/${fileId}/version`),
  /** What moving the file's waiting work to its current bytes (or to another file's) would do. Reads only. */
  previewVersionMigration: (
    fileId: number,
    body: { replacement_file_id?: number | null; decide?: Record<string, MigrationDecision> } = {},
  ) =>
    request<MigrationPreview>(`/library/files/${fileId}/version-migration/preview`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  applyVersionMigration: (
    fileId: number,
    body: { revision: string; decide: Record<string, MigrationDecision>; replacement_file_id?: number | null },
  ) =>
    request<MigrationResult>(`/library/files/${fileId}/version-migration/apply`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  extractZipFile: (
    file: File,
    folderId?: number | null,
    preserveStructure: boolean = true,
    createFolderFromZip: boolean = false,
    generateStlThumbnails: boolean = true
  ): Promise<ZipExtractResponse> => {
    const formData = new FormData();
    formData.append('file', file);
    const params = new URLSearchParams();
    if (folderId) params.set('folder_id', String(folderId));
    params.set('preserve_structure', String(preserveStructure));
    params.set('create_folder_from_zip', String(createFolderFromZip));
    params.set('generate_stl_thumbnails', String(generateStlThumbnails));
    return sendForm<ZipExtractResponse>(`/library/files/extract-zip?${params}`, formData);
  },
  updateLibraryFile: (id: number, data: LibraryFileUpdate) =>
    request<LibraryFile>(`/library/files/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  // -- photos attached to a library file (m233) --
  getLibraryFilePhotos: (fileId: number) => request<LibraryFilePhoto[]>(`/library/files/${fileId}/photos`),
  /** One photo per request: the server answers for exactly this file. */
  uploadLibraryFilePhoto: (fileId: number, file: File) => {
    const formData = new FormData();
    formData.append('file', file);
    return sendForm<LibraryFilePhoto>(`/library/files/${fileId}/photos`, formData);
  },
  updateLibraryFilePhoto: (fileId: number, photoId: number, caption: string | null) =>
    request<LibraryFilePhoto>(`/library/files/${fileId}/photos/${photoId}`, {
      method: 'PATCH',
      body: JSON.stringify({ caption }),
    }),
  deleteLibraryFilePhoto: (fileId: number, photoId: number) =>
    request<{ success: boolean }>(`/library/files/${fileId}/photos/${photoId}`, { method: 'DELETE' }),
  /** A photo full size, and its small copy — `<img>` URLs, so they carry the media token. */
  getLibraryFilePhotoUrl: (fileId: number, photoId: number) =>
    withMediaToken(`${API_BASE}/library/files/${fileId}/photos/${photoId}/image`),
  getLibraryFilePhotoThumbnailUrl: (fileId: number, photoId: number) =>
    withMediaToken(`${API_BASE}/library/files/${fileId}/photos/${photoId}/thumbnail`),
  /** Set (`https://…`) or clear (`null`) the operator's own link on a file. */
  setLibraryFileExternalUrl: (id: number, externalUrl: string | null) =>
    request<LibraryFile>(`/library/files/${id}/external-url`, {
      method: 'PUT',
      body: JSON.stringify({ external_url: externalUrl }),
    }),
  deleteLibraryFile: (id: number) =>
    request<{ status: string; message: string; trashed: boolean }>(`/library/files/${id}`, { method: 'DELETE' }),

  // ========== Library Trash (#1008) ==========
  previewLibraryPurge: (olderThanDays: number, includeNeverPrinted: boolean = true) =>
    request<LibraryPurgePreview>(
      `/library/purge/preview?older_than_days=${olderThanDays}&include_never_printed=${includeNeverPrinted}`,
    ),
  executeLibraryPurge: (olderThanDays: number, includeNeverPrinted: boolean = true) =>
    request<{ moved_to_trash: number }>('/library/purge', {
      method: 'POST',
      body: JSON.stringify({ older_than_days: olderThanDays, include_never_printed: includeNeverPrinted }),
    }),
  listLibraryTrash: (limit: number = 100, offset: number = 0) =>
    request<LibraryTrashListResponse>(`/library/trash?limit=${limit}&offset=${offset}`),
  restoreLibraryTrash: (fileId: number, force: boolean = false) =>
    request<{ status: string; id: number }>(
      `/library/trash/${fileId}/restore${force ? '?force=true' : ''}`,
      { method: 'POST' },
    ),
  // Which of these trashed files would recreate a byte-identical duplicate.
  // Restoring is the one remaining way duplicates can come back, so a bulk
  // restore asks once with the list rather than failing partway through.
  checkLibraryTrashRestore: (ids: number[]) =>
    request<TrashRestoreConflict[]>('/library/trash/restore-check', {
      method: 'POST',
      body: JSON.stringify({ ids }),
    }),
  hardDeleteLibraryTrash: (fileId: number) =>
    request<{ status: string }>(`/library/trash/${fileId}`, { method: 'DELETE' }),
  emptyLibraryTrash: () =>
    request<{ deleted: number; skipped_pinned: number }>('/library/trash', { method: 'DELETE' }),
  getLibraryTrashSettings: () =>
    request<LibraryTrashSettings>('/library/trash/settings'),
  updateLibraryTrashSettings: (body: LibraryTrashSettings) =>
    request<LibraryTrashSettings>('/library/trash/settings', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  getLibraryAutoPurgeStatus: () =>
    request<LibraryAutoPurgeStatus>('/library/trash/auto-purge/status'),

  // ========== Archive trash (#1008 follow-up) ==========
  listArchiveTrash: (limit: number = 100, offset: number = 0) =>
    request<ArchiveTrashListResponse>(`/archives/trash?limit=${limit}&offset=${offset}`),
  restoreArchiveTrash: (archiveId: number) =>
    request<{ status: string; id: number }>(`/archives/trash/${archiveId}/restore`, { method: 'POST' }),
  hardDeleteArchiveTrash: (archiveId: number) =>
    request<{ status: string }>(`/archives/trash/${archiveId}`, { method: 'DELETE' }),
  emptyArchiveTrash: () => request<{ deleted: number; retained: { id: number; reasons: string[] }[] }>('/archives/trash', { method: 'DELETE' }),
  getArchiveTrashSettings: () => request<ArchiveTrashSettings>('/archives/trash/settings'),
  updateArchiveTrashSettings: (body: ArchiveTrashSettings) =>
    request<ArchiveTrashSettings>('/archives/trash/settings', {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  // Library file notes (gh#3)
  getLibraryFileNotes: (fileId: number) =>
    request<LibraryFileNote[]>(`/library/files/${fileId}/notes`),
  createLibraryFileNote: (fileId: number, body: string) =>
    request<LibraryFileNote>(`/library/files/${fileId}/notes`, {
      method: 'POST',
      body: JSON.stringify({ body }),
    }),
  updateLibraryFileNote: (noteId: number, body: string) =>
    request<LibraryFileNote>(`/library/notes/${noteId}`, {
      method: 'PATCH',
      body: JSON.stringify({ body }),
    }),
  deleteLibraryFileNote: (noteId: number) =>
    request<{ success: boolean }>(`/library/notes/${noteId}`, { method: 'DELETE' }),

  getLibraryFileDownloadUrl: (id: number) => `${API_BASE}/library/files/${id}/download`,
  // A STEP file's view mesh — a binary STL the 3D viewer reads under its bound, never the original STEP.
  getLibraryFileViewMeshUrl: (id: number) => `${API_BASE}/library/files/${id}/view-mesh`,
  createLibrarySlicerToken: (fileId: number) =>
    request<{ token: string }>(`/library/files/${fileId}/slicer-token`, { method: 'POST' }),
  getLibrarySlicerDownloadUrl: (fileId: number, token: string, filename: string, fileType?: string | null) =>
    `${API_BASE}/library/files/${fileId}/dl/${token}/${encodeURIComponent(buildSlicerUrlFilename(filename, fileType))}`,
  downloadLibraryFile: async (id: number, filename?: string): Promise<void> => {
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/library/files/${id}/download`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const disposition = response.headers.get('Content-Disposition');
    const downloadFilename = parseContentDispositionFilename(disposition) || filename || `file_${id}`;
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = downloadFilename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },
  /**
   * A library file's bytes, for a viewer that parses them itself (the PDF
   * viewer). The download route with the session's headers — never a token in
   * a URL — so the file's own visibility rule decides.
   */
  getLibraryFileBytes: async (id: number, signal?: AbortSignal): Promise<ArrayBuffer> => {
    const headers: Record<string, string> = {};
    if (authToken) {
      headers['Authorization'] = `Bearer ${authToken}`;
    }
    const response = await fetch(`${API_BASE}/library/files/${id}/download`, { headers, signal });
    if (!response.ok) {
      // The status travels with the refusal: the viewer tells "not available" from a request that failed.
      throw new ApiError(`HTTP ${response.status}`, response.status);
    }
    return response.arrayBuffer();
  },
  // ``version`` is a cache-buster, applied BEFORE the token: appended after it,
  // a second ``?`` would land inside the token's value.
  getLibraryFileThumbnailUrl: (id: number, version?: string | number | null) =>
    withMediaToken(`${API_BASE}/library/files/${id}/thumbnail${version ? `?v=${encodeURIComponent(String(version))}` : ''}`),
  /** The full picture of an image file — the viewer's `<img>`; picture types only. */
  getLibraryFileImageUrl: (id: number) => withMediaToken(`${API_BASE}/library/files/${id}/image`),
  getLibraryFilePlateThumbnail: (id: number, plateIndex: number) =>
    withMediaToken(`${API_BASE}/library/files/${id}/plate-thumbnail/${plateIndex}`),
  getLibraryFileGcodeUrl: (id: number, plateId?: number | null) =>
    `${API_BASE}/library/files/${id}/gcode${plateId != null ? `?plate_id=${plateId}` : ''}`,
  moveLibraryFiles: (fileIds: number[], folderId: number | null) =>
    request<{ status: string; moved: number }>('/library/files/move', {
      method: 'POST',
      body: JSON.stringify({ file_ids: fileIds, folder_id: folderId }),
    }),
  bulkDeleteLibrary: (fileIds: number[], folderIds: number[]) =>
    request<{ deleted_files: number; deleted_folders: number; skipped_files: number }>('/library/bulk-delete', {
      method: 'POST',
      body: JSON.stringify({ file_ids: fileIds, folder_ids: folderIds }),
    }),
  getLibraryStats: () => request<LibraryStats>('/library/stats'),
  batchGenerateStlThumbnails: (options: {
    file_ids?: number[];
    folder_id?: number;
    all_missing?: boolean;
  }) =>
    request<BatchThumbnailResponse>('/library/generate-stl-thumbnails', {
      method: 'POST',
      body: JSON.stringify(options),
    }),
  // STEP thumbnails are made in the background: a request gives receipts, never a picture. Exactly one mode —
  // file ids, or a folder / all-missing selection read as a keyset page (`after_id` → `next_after_id`).
  createThumbnailJobs: (body: {
    file_ids?: number[];
    folder_id?: number;
    all_missing?: boolean;
    after_id?: number;
    limit?: number;
  }) =>
    request<ThumbnailJobResponse>('/library/thumbnail-jobs', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getThumbnailJobs: (epoch: string, ids: string[]) => {
    const params = new URLSearchParams({ epoch });
    for (const id of ids) params.append('ids', id);
    return request<ThumbnailJobStatus>(`/library/thumbnail-jobs?${params.toString()}`);
  },
  cancelThumbnailJob: (receiptId: string, epoch: string) =>
    request<ThumbnailJobItem>(
      `/library/thumbnail-jobs/${encodeURIComponent(receiptId)}?${new URLSearchParams({ epoch }).toString()}`,
      { method: 'DELETE' },
    ),
  printLibraryFile: (
    fileId: number,
    printerId: number,
    options?: {
      plate_id?: number;
      plate_name?: string;
      ams_mapping?: number[];
      /** Rack position per filament group on an H2C (upstream #1784). */
      nozzle_rack_choice?: Record<number, number>;
      feed_policy?: FeedPolicy;
      force_color_match?: boolean;
      allow_base_material_match?: boolean;
      /** The operator pointed at these trays (see PrintQueueItemCreate). */
      manual_mapping?: boolean;
      filament_overrides?: AutoQueueFilamentOverride[];
      bed_levelling?: CalibrationMode;
      flow_cali?: CalibrationMode;
      layer_inspect?: boolean;
      timelapse?: boolean;
      use_ams?: boolean;
      nozzle_offset_cali?: CalibrationMode;
      mesh_mode_fast_check?: boolean;
      execute_swap_macros?: boolean;
      swap_macro_events?: string[] | null;
      selected_macro_ids?: number[] | null;
      quantity?: number;
      project_id?: number;
      /** Pass 2: which line of the order the resulting print counts against.
       *  Only meaningful alongside `project_id`. */
      project_line_id?: number | null;
      cleanup_library_after_dispatch?: boolean;
    }
  ) =>
    request<BackgroundDispatchResponse>(
      `/library/files/${fileId}/print?printer_id=${printerId}`,
      {
        method: 'POST',
        body: options ? JSON.stringify(options) : undefined,
      }
    ),
  cancelBackgroundDispatchJob: (jobId: number) =>
    request<{
      status: 'cancelled' | 'cancelling';
      job_id: number;
      source_name: string;
      printer_id: number;
      printer_name: string;
    }>(`/background-dispatch/${jobId}`, {
      method: 'DELETE',
    }),
  // `projectPlates`: also the plates only the project's own settings name, for the Slice dialog.
  getLibraryFilePlates: (fileId: number, projectPlates = false) =>
    request<LibraryFilePlatesResponse>(`/library/files/${fileId}/plates${projectPlates ? '?project_plates=true' : ''}`),
  getLibraryGroupingMetadata: (ids: number[]) =>
    request<LibraryGroupingMetadata[]>(`/library/grouping-metadata?ids=${ids.join(',')}`),

  // Read-only plate object preview. One call for both sources: they differ only
  // in how the file is found. The archive route takes no plate — it answers for
  // archive.plate_index, because an archive records one executed print and
  // object ids are numbered per plate.
  getPlateObjects: (source: 'library' | 'archive', id: number, plate = 1) =>
    request<PlateObjectsResponse>(
      source === 'library'
        ? `/library/files/${id}/plate-objects?plate=${plate}`
        : `/archives/${id}/plate-objects`,
    ),
  getLibraryFileFilamentRequirements: (
    fileId: number,
    plateId?: number,
    requestId?: string,
    /** One entry per project slot rather than only the slots this plate
     * consumes — see `getArchiveFilamentRequirements` (#2712). */
    fullSlots?: boolean,
  ) => {
    const params = new URLSearchParams();
    if (plateId !== undefined) params.set('plate_id', String(plateId));
    if (requestId !== undefined) params.set('request_id', requestId);
    if (fullSlots) params.set('full_slots', 'true');
    const qs = params.toString();
    return request<{
      file_id: number;
      filename: string;
      filaments: Array<{
        slot_id: number;
        type: string;
        color: string;
        used_grams: number;
        used_meters: number;
        used_in_plate?: boolean;
        filament_type?: string;
      }>;
      track_switch_plan?: TrackSwitchPlan | null;
      object_slot_settings?: ObjectSlotSettings[];
      project_slot_settings?: ProjectSlotSettings;
      // The plate's mixes (G01·Н §8): never a row of ``filaments``, never mapped to a tray.
      mixed_filaments?: MixedFilament[];
    } & ProjectMixFields>(`/library/files/${fileId}/filament-requirements${qs ? `?${qs}` : ''}`);
  },

  // Git Backup
  getGitBackupConfig: () =>
    request<GitBackupConfig | null>('/git-backup/config'),

  saveGitBackupConfig: (config: GitBackupConfigCreate) =>
    request<GitBackupConfig>('/git-backup/config', {
      method: 'POST',
      body: JSON.stringify(config),
    }),

  updateGitBackupConfig: (config: Partial<GitBackupConfigCreate>) =>
    request<GitBackupConfig>('/git-backup/config', {
      method: 'PATCH',
      body: JSON.stringify(config),
    }),

  deleteGitBackupConfig: () =>
    request<{ message: string }>('/git-backup/config', { method: 'DELETE' }),

  testGitConnection: (repoUrl: string, token?: string, provider?: string, apiBaseUrl?: string, secretActions?: Record<'token', 'keep' | 'clear' | 'replace'>) => {
    return request<GitTestConnectionResponse>('/git-backup/test', {
      method: 'POST',
      body: JSON.stringify({ repo_url: repoUrl, token, provider, api_base_url: apiBaseUrl, secret_actions: secretActions }),
    });
  },

  testStoredGitConnection: () =>
    request<GitTestConnectionResponse>('/git-backup/test-stored', { method: 'POST' }),

  triggerGitBackup: () =>
    request<GitBackupTriggerResponse>('/git-backup/run', { method: 'POST' }),

  getGitBackupStatus: () =>
    request<GitBackupStatus>('/git-backup/status'),

  getGitBackupLogs: (limit: number = 50) =>
    request<GitBackupLog[]>(`/git-backup/logs?limit=${limit}`),

  clearGitBackupLogs: (keepLast: number = 10) =>
    request<{ deleted: number; message: string }>(`/git-backup/logs?keep_last=${keepLast}`, { method: 'DELETE' }),

  // Scheduled Local Backup (#884)
  getLocalBackupStatus: () =>
    request<LocalBackupStatus>('/local-backup/status'),
  checkLocalBackupPath: () =>
    request<LocalBackupPathCheck>('/local-backup/path-check'),
  triggerLocalBackup: () =>
    request<LocalBackupRunResponse>('/local-backup/run', { method: 'POST' }),
  listLocalBackups: () =>
    request<LocalBackupFile[]>('/local-backup/backups'),
  downloadLocalBackup: async (filename: string): Promise<Blob> => {
    const headers: Record<string, string> = {};
    if (authToken) headers.Authorization = `Bearer ${authToken}`;
    const response = await fetch(
      `${API_BASE}/local-backup/backups/${encodeURIComponent(filename)}/download`,
      { headers },
    );
    if (!response.ok) throw await backupDownloadRefusal(response);
    return response.blob();
  },
  restoreLocalBackup: (filename: string, calibrationReceipt?: string) =>
    request<{ success?: boolean; message?: string }>(
      `/local-backup/backups/${encodeURIComponent(filename)}/restore`,
      { method: 'POST', ...(calibrationReceipt ? { body: JSON.stringify({
        accept_calibration_residual: true, calibration_receipt: calibrationReceipt,
      }) } : {}) }
    ),
  deleteLocalBackup: (filename: string) =>
    request<LocalBackupDeleteResponse>(
      `/local-backup/backups/${encodeURIComponent(filename)}`,
      { method: 'DELETE' }
    ),

  // Obico AI failure detection (#172)
  getObicoStatus: () =>
    request<ObicoStatus>('/obico/status'),
  getObicoHistory: (params: { cursor?: string; limit?: number; printer_id?: number; verdict?: string } = {}) => {
    const query = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) if (value !== undefined) query.set(key, String(value));
    return request<ObicoHistoryPage>(`/obico/history?${query}`);
  },
  getObicoEvent: (printerId: number, eventId: string) =>
    request<ObicoEventDetail>(`/obico/printers/${printerId}/events/${encodeURIComponent(eventId)}`),
  getObicoEventImage: (printerId: number, eventId: string) =>
    fetchAuthorizedBlob(`${API_BASE}/obico/printers/${printerId}/events/${encodeURIComponent(eventId)}/image`),
  clearObicoHistory: () => request<{ deleted: number }>('/obico/history', { method: 'DELETE' }),
  getObicoPrinterStatus: () =>
    request<ObicoPrinterStatus>('/obico/printer-status'),

  // `token` omitted means "use the saved one" — the form never echoes a secret
  // back, so testing an already-configured server must not require retyping it.
  testObicoConnection: (url?: string, token?: string, secret_actions?: Record<string, SecretAction>) =>
    request<ObicoTestConnection>('/obico/test-connection', {
      method: 'POST',
      body: JSON.stringify({ url, token, secret_actions }),
    }),

  // OctoEverywhere AI failure detection (upstream Bambuddy)
  getOctoEverywhereStatus: () =>
    request<OctoEverywhereStatus>('/octoeverywhere/status'),
  getOctoEverywherePrinterStatus: () =>
    request<OctoEverywherePrinterStatus>('/octoeverywhere/printer-status'),
  // `api_key` omitted tests the saved key; a draft goes with secret_actions = replace.
  testOctoEverywhereConnection: (api_key?: string, confidence?: OctoEverywhereConfidence, secret_actions?: Record<string, SecretAction>) =>
    request<OctoEverywhereTestConnection>('/octoeverywhere/test-connection', {
      method: 'POST',
      body: JSON.stringify({ api_key, confidence, secret_actions }),
    }),

  // Server-side slicing (B.4) — Phase 2 of 0.5.x cycle
  sliceLibraryFile: (fileId: number, body: SliceRequest) =>
    request<SliceJobEnqueueResponse>(`/library/files/${fileId}/slice`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  previewLibrarySlicePlan: (fileId: number, body: SliceRequest) =>
    request<SlicePlanPreview>(`/library/files/${fileId}/slice-plan`, { method: 'POST', body: JSON.stringify(body) }),
  previewArchiveSlicePlan: (archiveId: number, body: SliceRequest) =>
    request<SlicePlanPreview>(`/archives/${archiveId}/slice-plan`, { method: 'POST', body: JSON.stringify(body) }),
  previewLibrarySliceMixes: (fileId: number, body: SliceRequest) =>
    request<SliceMixPreview>(`/library/files/${fileId}/slice-mixes`, { method: 'POST', body: JSON.stringify(body) }),
  previewArchiveSliceMixes: (archiveId: number, body: SliceRequest) =>
    request<SliceMixPreview>(`/archives/${archiveId}/slice-mixes`, { method: 'POST', body: JSON.stringify(body) }),
  sliceArchive: (archiveId: number, body: SliceRequest) =>
    request<SliceJobEnqueueResponse>(`/archives/${archiveId}/slice`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  // What the slicer makes of the objects with this body: its own 3MF, kept nowhere.
  previewLibraryGeometry: async (fileId: number, body: SliceRequest, signal?: AbortSignal): Promise<Blob> =>
    (await postForFile(`/library/files/${fileId}/geometry-preview`, body, signal)).blob(),
  previewArchiveGeometry: async (archiveId: number, body: SliceRequest, signal?: AbortSignal): Promise<Blob> =>
    (await postForFile(`/archives/${archiveId}/geometry-preview`, body, signal)).blob(),
  getSliceJob: (jobId: number) =>
    request<SliceJobState>(`/slice-jobs/${jobId}`),
  // "Assemble project" — dense layout of STL / OBJ models into project 3MFs, no slicer involved.
  assembleProject: (body: AssemblyRequest) =>
    request<SliceJobEnqueueResponse>('/library/assemble', { method: 'POST', body: JSON.stringify(body) }),
  relayoutFile: (fileId: number, body: RelayoutRequest) =>
    request<SliceJobEnqueueResponse>(`/library/files/${fileId}/relayout`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getAssemblyRecord: (fileId: number) =>
    request<AssemblyRecordResponse>(`/library/files/${fileId}/assembly`),
  getAssemblyPrinterInfo: (ref: PresetRef) =>
    request<AssemblyPrinterInfo>(
      `/library/assemble/printer-info?source=${encodeURIComponent(ref.source)}&id=${encodeURIComponent(ref.id)}`,
    ),
  getAssemblyJob: (jobId: number) =>
    request<AssemblyJobState>(`/slice-jobs/${jobId}`),
  cancelSliceJob: (jobId: number) =>
    request<void>(`/slice-jobs/${jobId}`, { method: 'DELETE' }),
  finishAssemblySearch: (jobId: number) =>
    request<void>(`/slice-jobs/${jobId}/finish-search`, { method: 'POST' }),
  // Unified slicer-preset listing — cloud + local + standard, deduped by name.
  // Drives the SliceModal preset dropdowns. See backend
  // routes/slicer_presets.py for the priority + dedup rules.
  // `refresh` bypasses the in-process cloud + bundled-preset caches on the
  // backend; the SliceModal's Refresh button passes true so a preset deleted in
  // Bambu Studio or Bambu Handy shows up without the TTL wait (#1581).
  getSlicerPresets: (options?: { refresh?: boolean }) =>
    request<UnifiedPresetsResponse>(options?.refresh ? '/slicer/presets?refresh=true' : '/slicer/presets'),
  // Canonical Bambu printer-model registry (long "Bambu Lab <model>" name →
  // normalized short code used in `@BBL <code>` cloud-preset filenames). The
  // slicerPrinterMatch classifier uses it to match cloud / standard presets
  // against the selected printer (#1325). Static reference data — safe to
  // cache aggressively.
  getPrinterModels: () =>
    request<Record<string, string>>('/slicer/printer-models'),
  // Online printers and the filaments loaded on them — the Slice dialog's
  // "only online printers" / "only loaded filaments" filters.
  getSlicerLoadedFilaments: () =>
    request<LoadedFilamentsResponse>('/slicer/loaded-filaments'),
  // Resolve one filament preset's flow-rate-relevant metadata on demand.
  // The unified listing exposes filament_flow_ratio only for local presets
  // (cloud / standard listings are thin); the Flow Rate verify-download
  // page calls this when a filament is picked to auto-prefill the
  // pass-1 baseline.
  getFilamentPresetInfo: (ref: PresetRef) =>
    request<FilamentPresetInfo>(
      `/slicer/filament-preset/info?source=${encodeURIComponent(ref.source)}&id=${encodeURIComponent(ref.id)}`,
    ),
  // Per-request progress proxy used by the SliceModal's filament-discovery
  // preview slice (the sidecar's CORS allowlist + same-origin policy stop
  // the browser from hitting /slice/progress/{id} directly).
  // ⚠️ Returns null rather than throwing: this is polled on a timer while a
  // preview slice runs, and one failed poll is not a failed slice. The id goes
  // through encodeURIComponent because it reaches us from the caller.
  getPreviewSliceProgress: async (requestId: string): Promise<SliceJobProgress | null> => {
    try {
      return await request<SliceJobProgress>(
        `/slicer/preview-progress/${encodeURIComponent(requestId)}`,
      );
    } catch {
      return null;
    }
  },
  // Reachability probe for a single slicer — used by the SliceModal to
  // disable a radio option when the picked slicer is offline. The backend
  // caches a sidecar's results for 30 s per (kind, url) so render-time polls don't hit
  // the wire on every dropdown open.
  getSlicerHealth: (slicer: 'orcaslicer' | 'bambu_studio') =>
    request<SlicerHealth>(`/slicer/health/${slicer}`),
  getSlicerSources: () => request<SlicerSources>('/slicer/sources'),
  rescanSlicerSources: () => request<SlicerSources>('/slicer/sources/rescan', { method: 'POST' }),

  // ── Slicer Pipelines (#1425) ────────────────────────────────────────────
  listSlicerPipelines: () =>
    request<SlicerPipelinesListResponse>('/slicer-pipelines/'),
  getSlicerPipeline: (id: number) =>
    request<SlicerPipeline>(`/slicer-pipelines/${id}`),
  createSlicerPipeline: (data: SlicerPipelineCreateRequest) =>
    request<SlicerPipeline>('/slicer-pipelines/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateSlicerPipeline: (id: number, data: SlicerPipelineUpdateRequest) =>
    request<SlicerPipeline>(`/slicer-pipelines/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteSlicerPipeline: (id: number) =>
    request<void>(`/slicer-pipelines/${id}`, { method: 'DELETE' }),
  getGitBackupCommits: (limit = 20) =>
    request<GitCommitListResponse>(`/git-backup/commits?limit=${limit}`),
  getGitRestorePreview: (ref: string) =>
    request<GitRestorePreview>(`/git-backup/restore/preview?ref=${encodeURIComponent(ref)}`),
  restoreFromGit: (body: GitRestoreRequest) =>
    request<GitRestoreResponse>('/git-backup/restore', { method: 'POST', body: JSON.stringify(body) }),

  // Flattened by the sidecar of `slicer` – the one the slice runs on – else the preferred one.
  getSlicerPresetValues: (
    ref: PresetRef,
    slicer?: 'orcaslicer' | 'bambu_studio' | null,
    slot: 'process' | 'printer' | 'filament' = 'process',
  ) =>
    request<SlicerPresetValues>(
      `/slicer/preset-values?source=${encodeURIComponent(ref.source)}&id=${encodeURIComponent(ref.id)}${
        slicer ? `&slicer=${slicer}` : ''
      }${slot !== 'process' ? `&slot=${slot}` : ''}`,
    ),

  // Local Presets (OrcaSlicer imports)
  getLocalPresets: () =>
    request<LocalPresetsResponse>('/local-presets/'),
  getLocalPresetDetail: (id: number) =>
    request<LocalPresetDetail>(`/local-presets/${id}`),
  importLocalPresets: (formData: FormData) =>
    fetch(`${API_BASE}/local-presets/import`, {
      method: 'POST',
      headers: authToken ? { 'Authorization': `Bearer ${authToken}` } : {},
      body: formData,
    }).then(async (res) => {
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `HTTP ${res.status}`);
      }
      return res.json() as Promise<ImportResponse>;
    }),
  createLocalPreset: (data: { name: string; preset_type: string; setting: Record<string, unknown> }) =>
    request<LocalPreset>('/local-presets/', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateLocalPreset: (id: number, data: { name?: string; setting?: Record<string, unknown> }) =>
    request<LocalPreset>(`/local-presets/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),
  deleteLocalPreset: (id: number) =>
    request<{ success: boolean }>(`/local-presets/${id}`, { method: 'DELETE' }),
  refreshBaseProfileCache: () =>
    request<{ refreshed: number; failed: number; total: number }>('/local-presets/base-cache/refresh', { method: 'POST' }),

  // Telegram Chats
  getTelegramChats: () => request<TelegramChat[]>('/telegram/chats'),
  createTelegramChat: (data: TelegramChatCreate) =>
    request<TelegramChat>('/telegram/chats', { method: 'POST', body: JSON.stringify(data) }),
  updateTelegramChat: (id: number, data: TelegramChatUpdate) =>
    request<TelegramChat>(`/telegram/chats/${id}`, { method: 'PUT', body: JSON.stringify(data) }),
  deleteTelegramChat: (id: number) =>
    request<void>(`/telegram/chats/${id}`, { method: 'DELETE' }),
  testTelegramChat: (id: number) =>
    request<{ status: string }>(`/telegram/chats/${id}/test`, { method: 'POST' }),
  getTelegramEvents: () => request<NotifyEventInfo[]>('/telegram/events'),

  // Per-(user, printer-model) PrintModal toggle preferences. The model
  // string is URI-encoded so models with characters like spaces or "/"
  // round-trip correctly.
  // ``null`` when nothing is saved yet for this model.
  getPrintOptionsPreference: (printerModel: string) =>
    request<PrintOptionsPreferenceResponse | null>(
      `/print-option-preferences/${encodeURIComponent(printerModel)}`,
    ),
  upsertPrintOptionsPreference: (printerModel: string, data: PrintOptionsPreferenceData) =>
    request<PrintOptionsPreferenceResponse>(
      `/print-option-preferences/${encodeURIComponent(printerModel)}`,
      { method: 'PUT', body: JSON.stringify(data) },
    ),

  // Admin preference ops — Settings → Print → Saved Profiles widget.
  // All gated server-side on USERS_READ (list) / USERS_UPDATE (writes).
  listAllPrintOptionsPreferences: () =>
    request<PrintOptionsPreferenceAdminEntry[]>('/print-option-preferences/admin/list'),
  adminUpsertPrintOptionsPreference: (
    userId: number,
    printerModel: string,
    data: PrintOptionsPreferenceData,
  ) =>
    request<PrintOptionsPreferenceResponse>(
      `/print-option-preferences/admin/${userId}/${encodeURIComponent(printerModel)}`,
      { method: 'PUT', body: JSON.stringify(data) },
    ),
  adminDeletePrintOptionsPreference: (userId: number, printerModel: string) =>
    request<void>(
      `/print-option-preferences/admin/${userId}/${encodeURIComponent(printerModel)}`,
      { method: 'DELETE' },
    ),
  adminCopyPrintOptionsPreference: (body: PrintOptionsPreferenceCopyRequest) =>
    request<PrintOptionsPreferenceResponse>('/print-option-preferences/admin/copy', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  // System fallback rows (user_id IS NULL) — per-model defaults the virtual
  // printer applies when a slicer omits the print-option flags.
  listSystemPrintOptionsPreferences: () =>
    request<PrintOptionsPreferenceResponse[]>('/print-option-preferences/system'),
  upsertSystemPrintOptionsPreference: (printerModel: string, data: PrintOptionsPreferenceData) =>
    request<PrintOptionsPreferenceResponse>(
      `/print-option-preferences/system/${encodeURIComponent(printerModel)}`,
      { method: 'PUT', body: JSON.stringify(data) },
    ),
  deleteSystemPrintOptionsPreference: (printerModel: string) =>
    request<void>(
      `/print-option-preferences/system/${encodeURIComponent(printerModel)}`,
      { method: 'DELETE' },
    ),

  // ---------------------------------------------------------------------------
  // Manual LDAP user provisioning (upstream Bambuddy #1298 / commit d6364646)
  // ---------------------------------------------------------------------------
  searchLDAPDirectory: (q: string) =>
    request<LDAPSearchResult[]>(`/auth/ldap/search?q=${encodeURIComponent(q)}`),
  provisionLDAPUser: (username: string) =>
    request<UserResponse>('/auth/ldap/provision', {
      method: 'POST',
      body: JSON.stringify({ username }),
    }),
};

// Telegram Chat types
export interface TelegramChat {
  id: number;
  chat_id: number;
  /** The Telegram provider (bot) this chat wrote to — its notifications come from that bot alone. */
  provider_id: number;
  label: string | null;
  group_id: number | null;
  group_name: string | null;
  user_id: number | null;
  username: string | null;
  is_active: boolean;
  notify_events: string[] | null;
  daily_digest: boolean;
  digest_format?: 'full' | 'compact' | 'production';
  digest_finance?: boolean;
  quiet_hours_enabled: boolean;
  quiet_hours_start: string | null;
  quiet_hours_end: string | null;
  progress_min_duration_minutes: number | null;
  printer_ids: number[] | null;
  /** A failure that is going on (`services/channel_failures.py`); all four are null when nothing is failing. */
  failing_since?: string | null;
  /** The last message that did not get through; null while only the bot itself fails. */
  failure_last_at?: string | null;
  failure_kind?: 'delivery' | 'bot_refused' | 'bot_silent' | 'integration_off' | null;
  failure_reason?: string | null;
  created_at: string;
  updated_at: string;
}

export interface TelegramChatCreate {
  chat_id: number;
  /** The bot to register the chat under; omitted = the bot that is running. */
  provider_id?: number;
  label?: string | null;
  group_id?: number | null;
  user_id?: number | null;
  is_active?: boolean;
  notify_events?: string[] | null;
  daily_digest?: boolean;
  digest_format?: 'full' | 'compact' | 'production';
  digest_finance?: boolean;
  quiet_hours_enabled?: boolean;
  quiet_hours_start?: string | null;
  quiet_hours_end?: string | null;
  progress_min_duration_minutes?: number | null;
  printer_ids?: number[] | null;
}

export interface TelegramChatUpdate {
  label?: string | null;
  group_id?: number | null;
  user_id?: number | null;
  is_active?: boolean;
  notify_events?: string[] | null;
  daily_digest?: boolean;
  digest_format?: 'full' | 'compact' | 'production';
  digest_finance?: boolean;
  quiet_hours_enabled?: boolean;
  quiet_hours_start?: string | null;
  quiet_hours_end?: string | null;
  progress_min_duration_minutes?: number | null;
  printer_ids?: number[] | null;
}

/**
 * One event a notification provider can subscribe to, as `GET /notifications/events`
 * returns it. The provider form and the provider card render their toggles from this
 * list instead of keeping their own — theirs had drifted to 18 of the 34 flags.
 */
export interface ProviderEventInfo {
  /** The provider column, e.g. `on_print_start`. */
  flag: string;
  /** Catalog events this flag governs — one, or several for the sensor aggregates. */
  event_types: string[];
  /** Catalog group: print / printer / filament / ams / queue / inventory / sensors. */
  group: string;
  /** Catalog severity; for an aggregate, the strictest of its events. */
  severity: string;
  /** Whether a new provider subscribes to it. */
  default: boolean;
  /** Whether the event can carry a camera frame, which a channel may leave out (`photo_skip_events`). */
  photo: boolean;
}

export interface NotifyEventInfo {
  event_type: string;
  category: string;
  label: string;
  default: boolean;
}

// AMS History types
export interface AMSHistoryPoint {
  recorded_at: string;
  humidity: number | null;
  humidity_raw: number | null;
  temperature: number | null;
}

export type HeaterSensorKind = 'nozzle' | 'nozzle_2' | 'bed' | 'chamber';

export interface HeaterHistoryPoint {
  recorded_at: string;
  value: number | null;
  target: number | null;
}

export interface HeaterSeries {
  sensor_kind: HeaterSensorKind;
  data: HeaterHistoryPoint[];
  min_value: number | null;
  max_value: number | null;
  avg_value: number | null;
}

export interface PrinterSensorHistoryResponse {
  printer_id: number;
  series: HeaterSeries[];
}

export interface AMSHistoryResponse {
  printer_id: number;
  ams_id: number;
  data: AMSHistoryPoint[];
  min_humidity: number | null;
  max_humidity: number | null;
  avg_humidity: number | null;
  min_temperature: number | null;
  max_temperature: number | null;
  avg_temperature: number | null;
}

// System Info types
/**
 * GET /system/database — what the database can say about itself.
 *
 * ⚠️ `mode` is not the dialect: `DATABASE_URL=embedded` reaches the engine as a
 * PostgreSQL URL, so "BamDude runs this server" / "a Windows service runs it" /
 * "somebody else's server" can only come from the backend's own settings.
 *
 * Every field is nullable because every probe is guarded on its own; the ones
 * that failed are named in `probes_failed` rather than silently reading as
 * "no data".
 */
export interface DbPoolStatus {
  dialect: string | null;
  config: Record<string, unknown> | null;
  current_size: number | null;
  checked_out: number | null;
  checked_in: number | null;
  overflow: number | null;
}

export interface DbSlowStatement {
  statement: string;
  count: number;
  total_ms: number;
  mean_ms: number;
}

export interface DbInstrumentation {
  query_threshold_ms: number;
  request_threshold_ms: number;
  source: 'pg_stat_statements' | 'in_process';
  reason: string | null;
  /** The same as a code, for the reader's own language. */
  reason_code: 'off' | 'no_extension' | 'no_extension_service' | null;
  slowest: DbSlowStatement[];
}

export interface DbSqliteHealth {
  journal_mode: string | null;
  page_size: number | null;
  page_count: number | null;
  freelist_count: number | null;
  busy_timeout_ms: number | null;
  cache_size: number | null;
  wal_bytes: number | null;
  shm_bytes: number | null;
}

export interface DbPostgresHealth {
  connections: { used: number; max: number };
  cache_hit_ratio: number | null;
  commits: number;
  rollbacks: number;
  deadlocks: number;
  temp_files: number;
  temp_bytes: number;
}

export interface DbHealth {
  engine: string;
  version: string | null;
  mode: 'sqlite' | 'embedded' | 'embedded_service' | 'external';
  size_bytes: number | null;
  pool: DbPoolStatus | null;
  instrumentation: DbInstrumentation;
  sqlite: DbSqliteHealth | null;
  postgres: DbPostgresHealth | null;
  largest_tables: { table: string; bytes: number; rows: number }[] | null;
  scans: { table: string; seq_scan: number; idx_scan: number }[] | null;
  probes_failed: string[];
}

export interface PreviewHealth {
  state: 'ready' | 'starting' | 'recovering' | 'unavailable';
  reason: 'not_started' | 'starting' | 'stopped' | 'startup_failed' | 'recovery_required'
    | 'broker_disconnected' | 'worker_restarting' | 'circuit_open' | 'ownership_uncertain'
    | 'broker_restarting' | 'broker_restart_blocked' | null;
  error_type: string | null;
  runtime_dir: string | null;
  recovery_required: boolean;
}

export interface CameraWorkerHealth {
  state: 'ready' | 'starting' | 'recovering' | 'unavailable' | 'stopped';
  reason: string | null;
  restart_count: number;
  next_retry_at: string | null;
}

export interface PartRenderWorkerHealth {
  state: 'ready' | 'degraded' | 'unavailable';
  reason: string | null;
  runtime: { version: string; pinned_at: string | null } | null;
  bundle: { sha256: string } | null;
  queue: { pending: number; failed: number } | null;
  last: { outcome: string; elapsed_ms: number } | null;
}

export interface StepPreviewState {
  /** The administrator's recorded choice: `enabled` / `disabled` / `none`. */
  choice: string;
  /** What the receipt says (`installed`, `missing`, `unsupported`, `unknown` or a closed reason) — never `works`. */
  bundle: string;
  /** `native` / `docker` / `windows_installer`: only a native install has the administrator's commands. */
  install_kind: string;
}

export interface SystemInfo {
  preview?: PreviewHealth;
  step_preview?: StepPreviewState;
  /** The local broker the workers below share; `reason` is a raw code (`disconnected`, `startup_failed`, …). */
  /** The broker and the worker group's supervision of it (worker group spec §4). */
  worker_broker?: {
    state: 'ready' | 'unavailable';
    reason: string | null;
    restarts?: number;
    last_lost_at?: string | null;
    blocked?: string[];
    attempt?: number;
    next_attempt_at?: string | null;
    waiting_for?: string | null;
    until?: string | null;
    blocked_by?: string | null;
  };
  analysis_worker?: { state: 'ready' | 'unavailable'; reason: string | null };
  assembly_worker?: { state: 'ready' | 'unavailable'; reason: string | null };
  library_file_worker?: { state: 'ready' | 'unavailable'; reason: string | null };
  part_render_worker?: PartRenderWorkerHealth;
  camera_worker?: CameraWorkerHealth;
  app: {
    version: string;
    base_dir: string;
    archive_dir: string;
    started_at: string | null;
    uptime_seconds: number | null;
    uptime_formatted: string | null;
  };
  database: {
    engine: 'SQLite' | 'PostgreSQL';
    version: string;
    archives: number;
    archives_completed: number;
    archives_failed: number;
    archives_printing: number;
    printers: number;
    filaments: number;
    projects: number;
    smart_plugs: number;
    total_print_time_seconds: number;
    total_print_time_formatted: string;
    total_filament_grams: number;
    total_filament_kg: number;
  };
  printers: {
    total: number;
    connected: number;
    connected_list: Array<{
      id: number;
      name: string;
      state: string;
      model: string;
    }>;
  };
  storage: {
    archive_size_bytes: number;
    archive_size_formatted: string;
    database_size_bytes: number;
    database_size_formatted: string;
    disk_total_bytes: number;
    disk_total_formatted: string;
    disk_used_bytes: number;
    disk_used_formatted: string;
    disk_free_bytes: number;
    disk_free_formatted: string;
    disk_percent_used: number;
  };
  system: {
    platform: string;
    platform_release: string;
    platform_version: string;
    architecture: string;
    hostname: string;
    python_version: string;
    uptime_seconds: number;
    uptime_formatted: string;
    boot_time: string;
  };
  memory: {
    total_bytes: number;
    total_formatted: string;
    available_bytes: number;
    available_formatted: string;
    used_bytes: number;
    used_formatted: string;
    percent_used: number;
  };
  cpu: {
    /** Physical cores; unknown on some machines and in some containers. */
    count: number | null;
    count_logical: number;
    percent: number;
  };
}

export interface StorageUsageCategory {
  key: string;
  label: string;
  bytes: number;
  formatted: string;
  percent_of_total: number;
}

export interface StorageUsageOtherItem {
  bucket: string;
  label: string;
  kind: 'system' | 'data';
  deletable: boolean;
  bytes: number;
  formatted: string;
  percent_of_total: number;
}

export interface StorageUsageResponse {
  roots: string[];
  total_bytes: number;
  total_formatted: string;
  categories: StorageUsageCategory[];
  other_breakdown: StorageUsageOtherItem[];
  scan_errors: number;
  generated_at: string;
  cache: {
    hit: boolean;
    age_seconds: number;
    max_age_seconds: number;
  };
}

// Library (File Manager) types

export interface LibraryFolderTree {
  /** Products this folder is a design for (m158). Empty array = unattached. */
  products: ProductRef[];
  id: number;
  name: string;
  parent_id: number | null;
  is_external: boolean;
  external_path: string | null;
  external_readonly: boolean;
  file_count: number;
  // #1770 + #2680: the folder's own timestamp (real on-disk mtime when the
  // external scan recorded one) against the newest activity anywhere in its
  // subtree — not just among immediate children. Drives the folder tree's
  // "sort by recent activity" mode.
  latest_activity_at: string | null;
  // Ownership (N56). ``can_*`` are for the current user: what the File Manager
  // may offer on this folder. The backend enforces the same rules.
  created_by_id: number | null;
  shared: boolean;
  can_write: boolean;
  can_rename: boolean;
  can_share: boolean;
  can_delete: boolean;
  children: LibraryFolderTree[];
}

export interface LibraryScanJob {
  id: number;
  folder_id: number;
  status: 'queued' | 'running' | 'finished' | 'failed';
  files_total: number;
  files_seen: number;
  files_added: number;
  files_updated: number;
  files_removed: number;
  folders_added: number;
  folders_removed: number;
  /** True when the walk came back empty against a stocked folder, so the
   *  deletion pass was refused. Usually an unreachable mount, never silence. */
  skipped_deletions: boolean;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface LibraryFolder {
  id: number;
  name: string;
  parent_id: number | null;
  /** What the folder's files are a design for. Empty array = unattached. */
  products: ProductRef[];
  is_external: boolean;
  external_path: string | null;
  external_readonly: boolean;
  external_show_hidden: boolean;
  file_count: number;
  // #1770: see LibraryFolderTree.latest_activity_at.
  latest_activity_at: string | null;
  // Ownership (N56). ``can_*`` are for the current user: what the File Manager
  // may offer on this folder. The backend enforces the same rules.
  created_by_id: number | null;
  shared: boolean;
  can_write: boolean;
  can_rename: boolean;
  can_share: boolean;
  can_delete: boolean;
  created_at: string;
  updated_at: string;
}

export interface FolderReadmeResponse {
  filename: string;
  content: string;
  truncated: boolean;
}

export interface LibraryFolderCreate {
  name: string;
  parent_id?: number | null;
  /** Products to link the folder to on creation. Cascades to its files
   *  server-side. */
  product_ids?: number[];
}

export interface ExternalFolderCreate {
  name: string;
  external_path: string;
  readonly?: boolean;
  show_hidden?: boolean;
  parent_id?: number | null;
}

export interface LibraryFolderUpdate {
  name?: string;
  parent_id?: number | null;
  // undefined = leave links untouched, [] = unlink from every product,
  // otherwise replace the whole list. A change cascades to the folder's
  // child files.
  product_ids?: number[];
  // Shared with everyone (N56): the owner or library:update_all; never an external folder.
  shared?: boolean;
}

export interface LibraryFileDuplicate {
  id: number;
  filename: string;
  folder_id: number | null;
  folder_name: string | null;
  created_at: string;
}

// Library trash (#1008)
export interface LibraryTrashItem {
  id: number;
  filename: string;
  file_size: number;
  thumbnail_path: string | null;
  folder_id: number | null;
  folder_name: string | null;
  created_by_id: number | null;
  created_by_username: string | null;
  deleted_at: string;
  auto_purge_at: string;
}

export interface TrashRestoreConflict {
  id: number;
  filename: string;
  existing_id: number;
  existing_filename: string;
}

export interface LibraryTrashListResponse {
  items: LibraryTrashItem[];
  total: number;
  retention_days: number;
}

export interface LibraryPurgePreview {
  count: number;
  total_bytes: number;
  sample_filenames: string[];
  older_than_days: number;
  include_never_printed: boolean;
}

export interface LibraryAutoPurgeLastRun {
  started_at: string;
  finished_at: string | null;
  /** -1 means "ran but the count was lost on process restart". */
  moved: number;
}

export interface LibraryAutoPurgeStatus {
  enabled: boolean;
  days: number;
  include_never_printed: boolean;
  last_run: LibraryAutoPurgeLastRun | null;
  next_run_at: string | null;
}

export interface LibraryTrashSettings {
  retention_days: number;
  auto_purge_enabled: boolean;
  auto_purge_days: number;
  auto_purge_include_never_printed: boolean;
}

export interface ArchiveTrashItem {
  id: number;
  filename: string;
  print_name: string | null;
  file_size: number | null;
  thumbnail_path: string | null;
  printer_id: number | null;
  project_id: number | null;
  status: string | null;
  created_by_id: number | null;
  created_by_username: string | null;
  deleted_at: string;
  auto_purge_at: string;
}

export interface ArchiveTrashListResponse {
  items: ArchiveTrashItem[];
  total: number;
  retention_days: number;
}

export interface ArchiveTrashSettings {
  retention_days: number;
}

export interface LibraryFile {
  /** Waiting jobs of this file still on a previous version (spec library-file-new-version §5); null while a share's hash may be stale. */
  version_lag?: VersionLag | null;
  /** A project assembled here: "Re-layout" is offered for it. */
  can_relayout?: boolean;
  id: number;
  folder_id: number | null;
  folder_name: string | null;
  /** What this file is a design for. Empty array = unattached. */
  products: ProductRef[];
  is_external: boolean;
  filename: string;
  file_path: string;
  file_type: string;
  // Composite tag array (m036) — drives badges + chip-row filter in the
  // file-manager. See ``compute_file_tags`` on the backend for the value
  // vocabulary. Examples:
  //   ['gcode']                         — raw .gcode upload
  //   ['gcode', '3mf', 'sliced']        — server-side slicer output
  //   ['3mf', 'multiplate']             — un-sliced multi-plate 3MF
  //   ['stl', 'makerworld']             — STL pulled from MakerWorld
  //   ['gcode', '3mf', 'multiplate', 'swap', 'sliced']  — the works
  file_tags: string[];
  file_size: number;
  file_hash: string | null;
  thumbnail_path: string | null;
  metadata: Record<string, unknown> | null;
  last_printed_at: string | null;
  duplicates: LibraryFileDuplicate[] | null;
  duplicate_count: number;
  // User tracking (Issue #206)
  created_by_id: number | null;
  created_by_username: string | null;
  created_at: string;
  updated_at: string;
  // See LibraryFileListItem.fs_modified_at — m129 / #2680.
  fs_modified_at: string | null;
  /** When the current bytes arrived — a new version keeps the row and its created_at; null without one. */
  version_at?: string | null;
  /** It came from DrukArmy: a mesh takes versions too. */
  drukarmy?: boolean;
  // Metadata fields
  print_name: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  object_count: number | null;
  // gcode_label_objects AND exclude_object. Badge in the list; the preview
  // modal explains what it means rather than hiding itself when false.
  skip_objects_supported: boolean;
  mqtt_recording?: boolean;
  mqtt_recording_bytes?: number;
  sliced_for_model: string | null;
  swap_compatible: boolean;
  /** Is `swap_compatible` a declaration, or the unknown's False? Decode both with `decodeSwapFact`. */
  swap_compatibility_known: boolean;
  // Provenance (m033) — populated for MakerWorld imports + slicer outputs.
  // ``source_type`` ∈ {"makerworld", "sliced", ...}; ``source_url`` is the
  // canonical link (e.g. MakerWorld profile URL). NULL for plain uploads.
  source_type?: string | null;
  source_url?: string | null;
  /** The operator's own link (m232) — http(s), set by hand in the details dialog. */
  external_url?: string | null;
  /** Photos attached to the file (m233). */
  photos_count?: number;
  /** Where a model source imported the file from (m235); null for every other file. */
  import_origin?: {
    source_type: string;
    title: string | null;
    creator: string | null;
    license: string | null;
    url: string | null;
  } | null;
}

/** One plate as the library card pages through it (vault 60-specs/library-multiplate-card-spec 4).
 *  Deeper detail - grams per slot, object names, bed, layers - stays behind /plates. */
export interface PlateSummary {
  index: number;
  name: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  object_count: number | null;
  filament_types: string[];
  has_thumbnail: boolean;
}

export interface LibraryFileListItem {
  /** Waiting jobs of this file still on a previous version (spec library-file-new-version §5); null while a share's hash may be stale. */
  version_lag?: VersionLag | null;
  id: number;
  folder_id: number | null;
  /** ⚠️ The LIST carries product IDS, not the `ProductRef[]` the single-file
   *  response has — names are omitted to keep the payload small. Anything that
   *  needs a name resolves it from a `['products']` query; anything that only
   *  counts links reads `product_ids.length`. */
  product_ids: number[];
  is_external: boolean;
  filename: string;
  file_type: string;
  // Composite tag array — see ``LibraryFile.file_tags``.
  file_tags: string[];
  file_size: number;
  thumbnail_path: string | null;
  duplicate_count: number;
  // User tracking (Issue #206)
  created_by_id: number | null;
  created_by_username: string | null;
  created_at: string;
  // Real on-disk mtime, external files only (m129 / #2680). NULL for uploads,
  // where ``created_at`` already IS when the file arrived. Read it through
  // ``fileActivityAt`` — never on its own, or an internal file loses its date.
  fs_modified_at: string | null;
  /** When the current bytes arrived — a new version keeps the row and its created_at; null without one. */
  version_at?: string | null;
  print_name: string | null;
  print_time_seconds: number | null;
  filament_used_grams: number | null;
  object_count: number | null;
  // gcode_label_objects AND exclude_object. Badge in the list; the preview
  // modal explains what it means rather than hiding itself when false.
  skip_objects_supported: boolean;
  mqtt_recording?: boolean;
  mqtt_recording_bytes?: number;
  sliced_for_model: string | null;
  /** WS-13 E5 H02 — can this TYPE be planned (the server's `is_plan_eligible`). An
   *  unsliced 3MF is eligible; «sliced» is `isPrintable` (the `gcode` tag), not this. */
  plan_eligible: boolean;
  swap_compatible: boolean;
  /** Is `swap_compatible` a declaration, or the unknown's False? Decode both with `decodeSwapFact`. */
  swap_compatibility_known: boolean;
  // True iff the 3MF carries 2+ plates (extracted at upload / m023 backfill).
  // Used to gate gallery rendering — single-plate files skip the per-card
  // gallery fetch entirely.
  is_multi_plate?: boolean;
  /** A project assembled here: "Re-layout" is offered for it. */
  can_relayout?: boolean;
  // spec 4 - plate 1's (or the only plate's) filament types in slot order, and
  // one compact slice per plate for a multi-plate file (empty otherwise). The
  // card pages through the slices without a /plates fetch. OPTIONAL: legacy
  // msw mocks build partial file shapes.
  filament_types?: string[];
  plate_summaries?: PlateSummary[];
  // Provenance (m033) — same semantics as ``LibraryFile``.
  source_type?: string | null;
  source_url?: string | null;
  /** The operator's own link (m232) — http(s), set by hand in the details dialog. */
  external_url?: string | null;
  /** Photos attached to the file (m233) — the card's photo mark. */
  photos_count?: number;
  notes_count: number;
  // Successful completions only — the backend increments it on completion, so
  // 0 means "never finished a print", not "never attempted one".
  print_count: number;
  // #1268 — user-authored tags (M2M). DISTINCT from ``file_tags`` above,
  // which is the computed system-badge array. OPTIONAL because legacy msw
  // mocks build partial file shapes; read sites use ``file.tags ?? []``.
  tags?: LibraryTagSummary[];
}

/** One plate, reduced to what decides its group. Colour is deliberately absent. */
export interface LibraryGroupingPlate {
  index: number;
  /** Sorted filament TYPES this plate needs. Never colours. */
  filament_types: string[];
  bed_type: string | null;
}

/** Everything the queue sequencer needs to group a file, straight from the DB. */
export interface LibraryGroupingMetadata {
  file_id: number;
  filename: string;
  sliced_for_model: string | null;
  nozzle_diameter: number | null;
  bed_type: string | null;
  /** Empty for a file that was never parsed — cannot be grouped, never
   *  "matches anything". */
  plates: LibraryGroupingPlate[];
}

// Full query surface of GET /library/files (task 1, 2026-08-29
// server-driven-lists) — consumed only by ``getLibraryFilesPaged``.
// ``folder_id`` / ``product_id`` / ``include_root`` / ``scope`` / ``tag_ids``
// / ``recursive`` mirror ``getLibraryFiles``'s positional params exactly.
// ⚠️ ``product_id``, not ``project_id``: the filter is "this PRODUCT's files"
// (its direct files ∪ the files of its linked folders), and an order has never
// had files of its own. The name here was the one the server never read.
export interface LibraryFileListParams {
  folder_id?: number | null;
  /** The product filter — the product's direct files ∪ the files of its
   *  linked folders, exactly as ``getLibraryFiles``' last positional param. */
  product_id?: number;
  include_root?: boolean;
  scope?: 'internal' | 'external';
  tag_ids?: number[];
  recursive?: boolean;
  /** Intersect tag filtering with folder_id rather than treating tags as global. */
  folder_scope?: boolean;
  q?: string;
  file_type?: string;
  unprinted_only?: boolean;
  username?: string;
  // `<name|date|size|type>_<asc|desc>` — see FileManagerPage's SortField/
  // SortDirection state, joined with an underscore (NOT ArchivesPage's
  // hyphen — the two endpoints picked different separators).
  sort_by?: string;
  page?: number;
  per_page?: number;
  all?: boolean;
}

// Envelope returned by GET /library/files when `page` is present — mirrors
// backend LibraryFileListPage / PaginationMeta (same field names as
// PaginatedArchiveResponse's `meta`).
export interface LibraryFileListPage {
  items: LibraryFileListItem[];
  meta: PaginationMeta;
}

// #1268 — user-authored library tags. Cross-cutting labels applied to
// files, DISTINCT from the computed ``file_tags`` system badges and from
// archive CSV tags. See backend/app/api/routes/library_tags.py.
export interface LibraryTagSummary {
  id: number;
  name: string;
}

export interface LibraryTag {
  id: number;
  name: string;
  file_count: number;
  /** System tags (m128) are handed out by the backend from the file itself and
   *  cannot be renamed, deleted or attached by hand. The catalog returns both
   *  kinds, so every consumer has to say which it wants. */
  is_system: boolean;
  /** Stable identifier a system tag is styled and translated by (`3mf`,
   *  `sliced`, …); null on user tags. */
  code: string | null;
  created_at: string;
  updated_at: string;
}

export interface LibraryTagBulkAssignResult {
  files_updated: number;
  associations_added: number;
  associations_removed: number;
}

// gh#3 - User-authored notes attached to library files
/** A photo attached to a library file (m233). Addressed by its id, through its file. */
export interface LibraryFilePhoto {
  id: number;
  library_file_id: number;
  /** The name the file came with — for display only. */
  original_name: string | null;
  content_type: string;
  file_size: number;
  width: number;
  height: number;
  caption: string | null;
  uploaded_by_name: string | null;
  created_at: string;
}

export interface LibraryFileNote {
  id: number;
  library_file_id: number;
  user_id: number | null;
  user_username: string | null;
  body: string;
  created_at: string;
  updated_at: string;
  can_edit: boolean;
}

export const LIBRARY_FILE_NOTE_MAX_LENGTH = 1000;

export interface LibraryFileUpdate {
  filename?: string;
  folder_id?: number | null;
  // undefined = leave untouched, [] = unlink from every product, otherwise
  // replace the whole list. ⚠️ A move without this field inherits the target
  // folder's products — send it explicitly when the move must NOT re-link.
  product_ids?: number[];
}

// -- A new version of a library file (spec library-file-new-version r3) ------------------------------

export interface VersionLag {
  /** Waiting jobs whose own copy is not the file's current bytes. */
  pending_on_previous: number;
  /** Waiting jobs without a copy of their own: they print the current file. */
  prints_current_file: number;
}

export interface VersionNotice {
  kind: 'parts_changed' | 'pairing_needed';
  library_file_id: number;
  at: string;
}

export interface LibraryNameMatch {
  id: number;
  filename: string;
  /** The row as it was read; a stage and its commit are refused if it changed since. */
  identity: string;
}

export interface VersionPlateSummary {
  filaments: Array<Record<string, unknown>>;
  grams: number | null;
  time_seconds: number | null;
  model: string | null;
  nozzle: string | null;
  sliced: boolean;
}

export interface PartDiff {
  key: string;
  name: string;
  old: number;
  new: number;
  kind: 'same' | 'count_changed' | 'added' | 'vanished';
}

/** «A vanished part and a new one with the same count — the same part?» */
export interface RenameOffer {
  old_key: string;
  new_key: string;
  old_name: string;
  new_name: string;
  count: number;
}

export interface PlateComparison {
  old: number | null;
  new: number | null;
  kind: 'paired' | 'ambiguous' | 'vanished' | 'added';
  /** For an ambiguous old plate: the new plates that fit it equally well. */
  candidates: number[];
  parts: PartDiff[];
  renames: RenameOffer[];
  old_summary: VersionPlateSummary | null;
  new_summary: VersionPlateSummary | null;
}

export interface VersionComparison {
  stage_id: string;
  identity: string;
  same_bytes: boolean;
  /** A visible file that already holds these bytes: the version is refused there. */
  duplicate_of: number | null;
  plates: PlateComparison[];
  renames: RenameOffer[];
}

export interface VersionCommitBody {
  stage_id: string;
  identity: string;
  /** Old plate → new plate, or null for "this plate is gone"; unanswered plates pair where unambiguous. */
  plate_pairs: Record<number, number | null>;
  accepted_renames: Array<[string, string]>;
}

export interface VersionWritten {
  id: number;
  filename: string;
  file_hash?: string | null;
  file_size?: number | null;
  outcome: 'written' | 'same_bytes';
}

export type MigrationDecision = 'keep' | 'move' | 'to_auto' | 'cancel';

/** One waiting queue job and what moving the file's work to its new version does to it. */
export interface MigrationJob {
  table: 'print_queue' | 'auto_queue';
  id: number;
  action: 'move' | 'decide' | 'untouched' | 'remove';
  reason: string | null;
  old_plate: number;
  new_plate: number | null;
  recomputed: Record<string, unknown>;
  /** For `decide`: the choices, the first being the default. */
  options: MigrationDecision[];
  line_id: number | null;
  printer_id: number | null;
  queue_id: number | null;
  position: number;
  fits: boolean;
  /** `false` — «output not checked»: the job's bytes are not described, or older than the previous version. */
  checked: boolean;
  /** The job's parts against its own snapshot. */
  parts: PartDiff[];
}

export interface MigrationLine {
  line_id: number;
  need: number;
  keep_ids: Array<[string, number]>;
  add: Array<{ product_plate_id: number; plate_index: number; quantity: number }>;
  remove: Array<[string, number]>;
}

export interface MigrationPreview {
  revision: string;
  file_id: number;
  replacement_id: number | null;
  plates: Array<VersionPlateSummary & { index: number }>;
  jobs: MigrationJob[];
  lines: MigrationLine[];
  held_printers: number[];
  /** Jobs on printers outside the caller's printer scope: counted, never listed. */
  hidden_jobs: number;
}

export interface MigrationResult {
  moved: number;
  added: number;
  removed: number;
  kept: number;
}

export interface LibraryVersionState {
  previous: { file_hash: string; origin: string; created_at: string | null; has_bytes: boolean } | null;
  lag: Record<string, unknown> | null;
}

export interface LibraryFileUploadResponse {
  id: number;
  filename: string;
  // Content-derived readiness. ``gcode`` means the container really holds
  // sliced G-code — see ``isPrintable`` and the printable-is-decided-by-content
  // rule. The backend has always sent this; the type simply never said so.
  file_tags: string[];
  file_type: string;
  file_size: number;
  thumbnail_path: string | null;
  duplicate_of: number | null;
  // What the backend did with the bytes that were sent. 'created' is a new row;
  // 'deduped' means the content was already in the library and `id`/`filename`
  // describe that existing row; 'restored' means the row existed but had lost
  // its file, and these bytes put it back.
  outcome: 'created' | 'deduped' | 'restored';
  // The name the upload carried, when it differs from the row that was used.
  superseded_name: string | null;
  metadata: Record<string, unknown> | null;
  // A new STEP file's background picture (additive — older servers send nothing).
  thumbnail_job?: ThumbnailJobTicket | null;
}

export interface LibraryStats {
  total_files: number;
  total_folders: number;
  total_size_bytes: number;
  files_by_type: Record<string, number>;
  disk_free_bytes: number;
  disk_total_bytes: number;
  disk_used_bytes: number;
}

export interface ZipExtractResult {
  filename: string;
  file_id: number;
  folder_id: number | null;
  thumbnail_job?: ThumbnailJobTicket | null;
}

export interface ZipExtractError {
  filename: string;
  error: string;
}

export interface ZipExtractResponse {
  extracted: number;
  // Entries whose content the library already held, so no row was created and
  // the extracted bytes were removed again. Reported so a ZIP that adds nothing
  // does not read as an extraction that silently failed.
  skipped_duplicates: number;
  folders_created: number;
  files: ZipExtractResult[];
  errors: ZipExtractError[];
}

// STL Thumbnail Generation types
export interface BatchThumbnailResult {
  file_id: number;
  filename: string;
  success: boolean;
  error?: string | null;
  // Closed reason, additive: an older server sends none (`use_thumbnail_jobs` for a STEP id, `too_small`, …).
  error_code?: string | null;
}

// A STEP file's view mesh as the server's one reader sees it (`library_view_mesh.view_mesh_state`).
export type ViewMeshState = 'ready' | 'missing' | 'stale' | 'too_large' | 'source_unverified';

// STEP thumbnail jobs — a receipt per file, or the closed reason none was queued. Never another actor's identity.
export type ThumbnailJobState = 'queued' | 'running' | 'succeeded' | 'failed' | 'canceled';

export interface ThumbnailJobItem {
  file_id: number;
  receipt_id: string | null;
  state: ThumbnailJobState | null;
  error_code: string | null;
}

export interface ThumbnailJobResponse {
  jobs_epoch: string;
  results: ThumbnailJobItem[];
  next_after_id: number | null;
}

export interface ThumbnailJobStatus {
  jobs_epoch: string;
  receipts: ThumbnailJobItem[];
  // Unknown and not-yours-to-read look the same on purpose.
  missing: string[];
}

// A new STEP file's background picture, on its upload answer (additive).
export interface ThumbnailJobTicket {
  jobs_epoch: string | null;
  receipt_id: string | null;
  state: ThumbnailJobState | null;
  error_code: string | null;
}

export interface BatchThumbnailResponse {
  processed: number;
  succeeded: number;
  failed: number;
  results: BatchThumbnailResult[];
}

// Discovery types
export interface DiscoveredPrinter {
  serial: string;
  name: string;
  ip_address: string;
  model: string | null;
  discovered_at: string | null;
}

export interface DiscoveryStatus {
  running: boolean;
}

export interface DiscoveryInfo {
  is_docker: boolean;
  ssdp_running: boolean;
  scan_running: boolean;
  subnets: string[];
}

export interface SubnetScanStatus {
  running: boolean;
  scanned: number;
  total: number;
}

// Discovery API
export const discoveryApi = {
  getInfo: () => request<DiscoveryInfo>('/discovery/info'),

  getStatus: () => request<DiscoveryStatus>('/discovery/status'),

  startDiscovery: (duration: number = 10) =>
    request<DiscoveryStatus>(`/discovery/start?duration=${duration}`, { method: 'POST' }),

  stopDiscovery: () =>
    request<DiscoveryStatus>('/discovery/stop', { method: 'POST' }),

  getDiscoveredPrinters: () =>
    request<DiscoveredPrinter[]>('/discovery/printers'),

  // Subnet scanning (for Docker environments)
  startSubnetScan: (subnet: string, timeout: number = 1.0) =>
    request<SubnetScanStatus>('/discovery/scan', {
      method: 'POST',
      body: JSON.stringify({ subnet, timeout }),
    }),

  getScanStatus: () => request<SubnetScanStatus>('/discovery/scan/status'),

  stopSubnetScan: () =>
    request<SubnetScanStatus>('/discovery/scan/stop', { method: 'POST' }),
};

// Virtual Printer types
// Three supported modes after the m002 migration purged the legacy
// ``immediate`` / ``review`` / ``queue`` values.
export type VirtualPrinterMode = 'print_queue' | 'auto_queue' | 'file_manager' | 'proxy';

export interface VirtualPrinterProxyStatus {
  running: boolean;
  target_host: string;
  ftp_port: number;
  mqtt_port: number;
  ftp_connections: number;
  mqtt_connections: number;
}

export interface VirtualPrinterStatus {
  enabled: boolean;
  running: boolean;
  runtime_state?: 'running' | 'stopping' | 'stopped';
  runtime_proven?: boolean;
  mode: VirtualPrinterMode;
  name: string;
  serial: string;
  model: string;
  model_name: string;
  pending_files: number;
  target_printer_ip?: string;  // For proxy mode
  proxy?: VirtualPrinterProxyStatus;  // For proxy mode
}

export interface VirtualPrinterSettings {
  enabled: boolean;
  access_code_set: boolean;
  mode: VirtualPrinterMode;
  model: string;
  target_printer_id: number | null;  // For proxy mode
  remote_interface_ip: string | null;  // For SSDP proxy across networks
  // 'metadata' uses the 3MF's embedded print_name (creator-baked title);
  // 'filename' uses the FTP-uploaded filename so renames in BambuStudio's
  // "send to printer" dialog surface in the archive (#1152, audit B.14).
  archive_name_source: 'metadata' | 'filename';
  status: VirtualPrinterStatus;
}

export interface NetworkInterface {
  name: string;
  ip: string;
  netmask: string;
  subnet: string;
  is_alias?: boolean;
  label?: string;
}

export interface VirtualPrinterModels {
  models: Record<string, string>;  // SSDP code -> display name
  default: string;
}

// Virtual Printer API
/** A virtual printer the signed-in person may send to with their own code (N37). */
export interface VPConnectPrinter {
  id: number;
  name: string;
  mode: 'file_manager' | 'print_queue' | 'auto_queue';
  model: string;
  model_name: string;
  serial: string;
  address: string;
  target_printer_name: string | null;
  /** Queue modes: only Print in the slicer queues a file; Send keeps it in the library (#153). */
  send_to_library: boolean;
  running: boolean;
}

export interface VPConnectInfo {
  instructions: string;
  printers: VPConnectPrinter[];
}

/** The shared CA certificate every virtual printer presents — imported once
 *  into the slicer's trust store. Only the public certificate is returned. */
export interface VPCaCertificate {
  pem: string;
  fingerprint_sha256: string;
  not_valid_after: string;
}

export type VPDiagnosticStatus = 'pass' | 'fail' | 'warn' | 'skip';

export interface VPDiagnosticCheck {
  id:
    | 'enabled'
    | 'running'
    | 'bind_interface'
    | 'access_code'
    | 'target_printer'
    | 'port_ftps'
    | 'port_mqtt'
    | 'port_bind'
    | 'privileged_ports'
    | 'certificate'
    | 'slicer_trust';
  status: VPDiagnosticStatus;
  params: Record<string, string | number>;
}

export interface VPDiagnosticResult {
  vp_id: number;
  vp_name: string;
  mode: string;
  overall: 'ok' | 'warnings' | 'problems';
  checks: VPDiagnosticCheck[];
}

export const virtualPrinterApi = {
  getSettings: () => request<VirtualPrinterSettings>('/settings/virtual-printer'),

  getModels: () => request<VirtualPrinterModels>('/settings/virtual-printer/models'),

  updateSettings: (data: {
    enabled?: boolean;
    access_code?: string;
    secret_actions?: Record<string, SecretAction>;
    mode?: VirtualPrinterMode;
    model?: string;
    target_printer_id?: number;
    remote_interface_ip?: string;
    archive_name_source?: 'metadata' | 'filename';
  }) => {
    return request<VirtualPrinterSettings>('/settings/virtual-printer', {
      method: 'PUT',
      body: JSON.stringify(data),
    });
  },
};

// Multi Virtual Printer API
export interface VirtualPrinterConfig {
  id: number;
  name: string;
  enabled: boolean;
  mode: VirtualPrinterMode;
  model: string | null;
  model_name: string | null;
  nozzle_diameter: VPNozzleDiameter;
  nozzle_flow: VPNozzleFlow;
  access_code_set: boolean;
  serial: string;
  target_printer_id: number | null;
  /** Library folder where files arriving via FTP land (m040). null = library root. */
  target_folder_id: number | null;
  auto_dispatch: boolean;
  /** When true (auto_queue mode), VP intake auto-pins per-slot type+color from each 3MF
   *  as `force_color_match` overrides so the eligibility scheduler refuses printers
   *  loaded with the right material in the wrong colour (#1188). */
  queue_force_color_match: boolean;
  save_ams_mapping: boolean;
  /** Queue modes (#153): only an upload the slicer prints (Print) is queued; a Send stays in
   *  the library. On for a VP made now, off for one that existed before. */
  send_to_library: boolean;
  /** Per-VP opt-in for auto-print G-code injection (#1516). When on, files this VP
   *  queues (print_queue or auto_queue mode) carry gcode_injection=True so the
   *  dispatcher splices the per-model start/end snippets. No-op unless snippets exist. */
  gcode_injection: boolean;
  bind_ip: string | null;
  remote_interface_ip: string | null;
  /** Tailscale per-VP cert provisioning (#1070) — defaults to true (off). */
  tailscale_disabled: boolean;
  position: number;
  status: {
    running: boolean;
    runtime_state?: 'running' | 'stopping' | 'stopped';
    runtime_proven?: boolean;
    pending_files: number;
    tailscale_disabled?: boolean;
    proxy?: VirtualPrinterProxyStatus;
  };
}

/** Host-level Tailscale identity returned by `GET /virtual-printers/tailscale-status`
 *  (#1070 post-rip-out). Surfaces the IP + MagicDNS hostname users paste into the
 *  slicer when reaching the VP over Tailscale; cert-trust is unaffected. */
export interface TailscaleStatusResponse {
  available: boolean;
  hostname: string;
  tailnet_name: string;
  fqdn: string;
  tailscale_ips: string[];
  error: string | null;
}

export interface VirtualPrinterListResponse {
  printers: VirtualPrinterConfig[];
  models: Record<string, string>;
  // Serial family (first 3 characters) per model code: tells apart codes of one name (H2C: O1C 094, O1C2 31B).
  model_serial_prefixes?: Record<string, string>;
}

export type VPNozzleDiameter = '0.2' | '0.4' | '0.6' | '0.8';
export type VPNozzleFlow = 'standard' | 'high_flow' | 'tpu_high_flow' | 'e3d_high_flow';

export const multiVirtualPrinterApi = {
  list: () => request<VirtualPrinterListResponse>('/virtual-printers'),

  get: (id: number) => request<VirtualPrinterConfig>(`/virtual-printers/${id}`),

  getTailscaleStatus: () =>
    request<TailscaleStatusResponse>('/virtual-printers/tailscale-status'),

  getCaCertificate: () =>
    request<VPCaCertificate>('/virtual-printers/ca-certificate'),

  // The signed-in person's own access code for the virtual printers (N37); renewing replaces it.
  getMyAccessCode: () => request<{ code: string }>('/virtual-printers/my-access-code'),
  renewMyAccessCode: () => request<{ code: string }>('/virtual-printers/my-access-code', { method: 'POST' }),

  // What the signed-in person enters in their slicer (N37).
  getConnectInfo: () => request<VPConnectInfo>('/virtual-printers/connect-info'),

  // A script that adds the CA to Bambu Studio and OrcaSlicer, with the CA
  // written into it: 'windows' (.cmd) or 'unix' (.sh, Linux and macOS).
  getCaCertificateInstaller: (platform: 'windows' | 'unix') =>
    request<{ filename: string; content: string }>(`/virtual-printers/ca-certificate/installer/${platform}`),

  diagnose: (id: number) =>
    request<VPDiagnosticResult>(`/virtual-printers/${id}/diagnostic`),

  create: (data: {
    name?: string;
    enabled?: boolean;
    mode?: string;
    model?: string;
    nozzle_diameter?: VPNozzleDiameter;
    nozzle_flow?: VPNozzleFlow;
    access_code?: string;
    target_printer_id?: number;
    target_folder_id?: number;
    auto_dispatch?: boolean;
    queue_force_color_match?: boolean;
    save_ams_mapping?: boolean;
    send_to_library?: boolean;
    gcode_injection?: boolean;
    bind_ip?: string;
    remote_interface_ip?: string;
    tailscale_disabled?: boolean;
  }) =>
    request<VirtualPrinterConfig>('/virtual-printers', {
      method: 'POST',
      body: JSON.stringify(data),
    }),

  update: (id: number, data: {
    name?: string;
    enabled?: boolean;
    mode?: string;
    model?: string;
    nozzle_diameter?: VPNozzleDiameter;
    nozzle_flow?: VPNozzleFlow;
    access_code?: string;
    target_printer_id?: number;
    /** Explicitly null out target_printer_id (Pydantic can't distinguish "absent" from "null"). */
    clear_target_printer?: boolean;
    target_folder_id?: number;
    /** Explicitly null out target_folder_id (m040). null = files land at library root. */
    clear_target_folder?: boolean;
    auto_dispatch?: boolean;
    queue_force_color_match?: boolean;
    save_ams_mapping?: boolean;
    send_to_library?: boolean;
    gcode_injection?: boolean;
    bind_ip?: string;
    remote_interface_ip?: string;
    tailscale_disabled?: boolean;
  }) =>
    request<VirtualPrinterConfig>(`/virtual-printers/${id}`, {
      method: 'PUT',
      body: JSON.stringify(data),
    }),

  remove: (id: number) =>
    request<{ detail: string; id: number }>(`/virtual-printers/${id}`, {
      method: 'DELETE',
    }),
};

// Firmware API Types
export interface AvailableFirmwareVersion {
  version: string;
  file_available: boolean;
  download_url: string | null;
  release_notes: string | null;
  release_time: string | null;
}

export interface FirmwareUpdateInfo {
  printer_id: number;
  printer_name: string;
  model: string | null;
  current_version: string | null;
  latest_version: string | null;
  update_available: boolean;
  download_url: string | null;
  release_notes: string | null;
  available_versions: AvailableFirmwareVersion[];
}

export interface FirmwareUploadPrepare {
  can_proceed: boolean;
  sd_card_present: boolean;
  sd_card_free_space: number;
  firmware_size: number;
  space_sufficient: boolean;
  update_available: boolean;
  current_version: string | null;
  latest_version: string | null;
  target_version: string | null;
  firmware_filename: string | null;
  errors: string[];
}

export interface FirmwareUploadStatus {
  status: 'idle' | 'preparing' | 'downloading' | 'uploading' | 'complete' | 'error';
  progress: number;
  message: string;
  error: string | null;
  firmware_filename: string | null;
  firmware_version: string | null;
}

// Firmware API
export const firmwareApi = {
  checkUpdates: () =>
    request<{ updates: FirmwareUpdateInfo[]; updates_available: number }>('/firmware/updates'),

  checkPrinterUpdate: (printerId: number) => firmwareUpdateReads(printerId),

  prepareUpload: (printerId: number, version?: string) =>
    request<FirmwareUploadPrepare>(
      `/firmware/updates/${printerId}/prepare${version ? `?version=${encodeURIComponent(version)}` : ''}`,
    ),

  startUpload: (printerId: number, version?: string) =>
    request<{ started: boolean; message: string }>(
      `/firmware/updates/${printerId}/upload${version ? `?version=${encodeURIComponent(version)}` : ''}`,
      { method: 'POST' },
    ),

  getUploadStatus: (printerId: number) =>
    request<FirmwareUploadStatus>(`/firmware/updates/${printerId}/upload/status`),

  // Bulk (mass) firmware update
  previewBatch: (targets: { printer_id: number; version?: string }[]) =>
    request<{ groups: FirmwarePreviewGroup[] }>('/firmware/batch/preview', {
      method: 'POST',
      body: JSON.stringify({ targets }),
    }),
  startBatch: (targets: { printer_id: number; version?: string }[], skipPrinting = true) =>
    request<{ run_id: number }>('/firmware/batch', {
      method: 'POST',
      body: JSON.stringify({ targets, skip_printing: skipPrinting }),
    }),
  getBatch: (runId: number) => request<FirmwareBatchRun>(`/firmware/batch/${runId}`),
  listBatches: (activeOnly = false) =>
    request<FirmwareBatchRun[]>(`/firmware/batch${activeOnly ? '?active_only=true' : ''}`),
  downloadToStore: (model: string, version: string) =>
    request<{ model: string; version: string; cached: boolean }>('/firmware/store/download', {
      method: 'POST',
      body: JSON.stringify({ model, version }),
    }),
};

export interface FirmwarePreviewGroup {
  model: string;
  printer_ids: number[];
  available_versions: string[];
  cached_versions: string[];
  default_version: string | null;
  remote_apply: boolean;
  skipped_printer_ids: number[];
}
export interface FirmwareBatchItem {
  printer_id: number;
  model: string;
  from_version: string | null;
  to_version: string;
  status: string;
  message: string | null;
  error: string | null;
  percent?: number | null;
}
export interface FirmwareBatchRun {
  id: number;
  created_at: string | null;
  source: string;
  status: string;
  total: number;
  succeeded: number;
  skipped: number;
  failed: number;
  items: FirmwareBatchItem[];
}

// Support types
export interface DebugLoggingState {
  enabled: boolean;
  enabled_at: string | null;
  duration_seconds: number | null;
}

export interface LogEntry {
  timestamp: string;
  level: string;
  logger_name: string;
  message: string;
}

export interface LogsResponse {
  entries: LogEntry[];
  total_in_file: number;
  filtered_count: number;
}

// Support API
export const supportApi = {
  getDebugLoggingState: () =>
    request<DebugLoggingState>('/support/debug-logging'),

  setDebugLogging: (enabled: boolean) =>
    request<DebugLoggingState>('/support/debug-logging', {
      method: 'POST',
      body: JSON.stringify({ enabled }),
    }),

  /** Start building the support bundle on the server: a download job (kind ``support``).
   *
   * A day of DEBUG log can take minutes to pack, longer than a reverse proxy
   * keeps one request open; the page follows the job and saves the ready ZIP
   * through the browser's own download (``mintSupportBundleUrl``).
   * ``mqttPrinterIds`` attaches those printers' MQTT recordings. Empty by
   * default and never implied: unlike everything else in the ZIP those files
   * are raw, carrying the printer's serial and LAN addresses.
   */
  createSupportBundleJob: (mqttPrinterIds: number[] = []) => {
    const query = mqttPrinterIds.length ? `?mqtt_printer_ids=${mqttPrinterIds.join(',')}` : '';
    return request<DownloadJob>(`/support/bundle-jobs${query}`, { method: 'POST' });
  },
  listSupportBundleJobs: () => request<{ jobs: DownloadJob[] }>('/support/bundle-jobs'),
  getSupportBundleJob: (jobId: string) => request<DownloadJob>(`/support/bundle-jobs/${jobId}`),
  cancelSupportBundleJob: (jobId: string) =>
    request<DownloadJob>(`/support/bundle-jobs/${jobId}`, { method: 'DELETE' }),
  mintSupportBundleUrl: (jobId: string, acceptPartial = false) =>
    request<DownloadUrl>(`/support/bundle-jobs/${jobId}/download-token`, {
      method: 'POST',
      body: JSON.stringify({ accept_partial: acceptPartial }),
    }),

  getLogs: (params?: { limit?: number; level?: string; search?: string }) => {
    const searchParams = new URLSearchParams();
    if (params?.limit) searchParams.set('limit', params.limit.toString());
    if (params?.level) searchParams.set('level', params.level);
    if (params?.search) searchParams.set('search', params.search);
    const query = searchParams.toString();
    return request<LogsResponse>(`/support/logs${query ? `?${query}` : ''}`);
  },

  clearLogs: () =>
    request<{ message: string }>('/support/logs', { method: 'DELETE' }),

  // The current log is separate from daily archives; only archives can be deleted.
  listLogArchives: () =>
    request<{
      archives: { filename: string; size_bytes: number; mtime: string }[];
      current?: { filename: string; size_bytes: number; mtime: string } | null;
    }>(
      '/support/log-archives',
    ),

  downloadLogArchive: async (filename: string) => {
    const headers: Record<string, string> = {};
    if (authToken) headers['Authorization'] = `Bearer ${authToken}`;
    const path = filename === 'bamdude.log'
      ? '/support/logs/download'
      : `/support/log-archives/${encodeURIComponent(filename)}/download`;
    const response = await fetch(`${API_BASE}${path}`, { headers });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP ${response.status}`);
    }
    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    window.URL.revokeObjectURL(url);
  },

  deleteLogArchive: (filename: string) =>
    request<{ message: string }>(
      `/support/log-archives/${encodeURIComponent(filename)}`,
      { method: 'DELETE' },
    ),
};

// Macros
export interface SwapProfile {
  id: string;
  label: string;
  description?: string | null;
  models: string[];
}

export type MacroActionType = 'gcode' | 'mqtt_action';

export interface MQTTActionChoice {
  value: string;
  label: string;
  i18n_key: string;
}

/** The single argument an MQTT action takes, described by the server so the
 *  editor can render the right control without knowing the action. */
export interface MQTTActionParam {
  kind: string;
  i18n_key: string;
  default: string | null;
  choices: MQTTActionChoice[];
  min_value: number | null;
  max_value: number | null;
  unit: string | null;
}

export interface MQTTMacroAction {
  id: string;
  label: string;
  i18n_key: string;
  param: MQTTActionParam | null;
}

export interface Macro {
  id: number;
  name: string;
  description: string | null;
  printer_models: string[];
  swap_mode_only: boolean;
  swap_profile: string | null;
  event: string;
  action_type: MacroActionType;
  mqtt_action: string | null;
  mqtt_action_param: string | null;
  trigger_layer: number | null;
  delay_seconds: number;
  gcode: string;
  is_custom: boolean;
  enabled: boolean;
  created_at: string;
  updated_at: string;
}

export interface MacroCreate {
  name: string;
  description?: string | null;
  printer_models: string[];
  swap_mode_only: boolean;
  swap_profile?: string | null;
  event: string;
  action_type?: MacroActionType;
  mqtt_action?: string | null;
  mqtt_action_param?: string | null;
  trigger_layer?: number | null;
  delay_seconds?: number;
  gcode: string;
  enabled: boolean;
}

export interface MacroUpdate {
  name?: string;
  description?: string | null;
  printer_models?: string[];
  swap_mode_only?: boolean;
  swap_profile?: string | null;
  event?: string;
  action_type?: MacroActionType;
  mqtt_action?: string | null;
  mqtt_action_param?: string | null;
  trigger_layer?: number | null;
  delay_seconds?: number;
  gcode?: string;
  enabled?: boolean;
}

export interface MacroMeta {
  events: Record<string, string>;
  // Events for which the "Swap profile" picker is relevant.
  swap_events: string[];
  printer_models: Record<string, string>;
  swap_profiles: SwapProfile[];
  mqtt_actions: MQTTMacroAction[];
}

export interface MacroExecuteResponse {
  success: boolean;
  message: string;
  sequence_id: number | null;
}

// Bug Report API
export type InstallMethod =
  | 'compose'
  | 'docker_run'
  | 'panel'
  | 'windows_installer'
  | 'install_script'
  | 'git_clone'
  | 'other';
export type HostKind = 'linux' | 'nas' | 'unraid' | 'proxmox' | 'arm_sbc' | 'windows' | 'macos' | 'other';
export type FrontKind = 'none' | 'reverse_proxy' | 'tunnel' | 'vpn' | 'other';
export type DatabaseLocation = 'same_host' | 'lan_server' | 'managed_cloud' | 'other';
export type DatabaseMode = 'sqlite' | 'embedded_child' | 'embedded_service' | 'external_postgres';

/** What the operator says about the install; saved with it and prefilled next time. Every answer is optional. */
export interface EnvironmentSurvey {
  install_method?: InstallMethod;
  install_method_other?: string;
  host?: HostKind;
  host_other?: string;
  front?: FrontKind;
  front_other?: string;
  database_location?: DatabaseLocation;
  database_location_other?: string;
  notes?: string;
}

/** What the install detects about itself, beside the survey answered last time. */
export interface BugReportEnvironment {
  database_mode: DatabaseMode;
  container: { in_container: boolean; runtime: string | null };
  os: { platform: string; release: string; architecture: string };
  survey: EnvironmentSurvey | null;
}

export type ContactChannel = 'telegram' | 'whatsapp' | 'signal' | 'phone' | 'email' | 'other';

/** A way to reach the reporter: sent to the relay's closed admin only, never into the public issue. */
export interface Contact {
  channel: ContactChannel;
  value: string;
}

export type PackStatus = 'none' | 'pending' | 'uploading' | 'uploaded' | 'failed' | 'unsupported';
export type PackError =
  | 'too_large'
  | 'token_expired'
  | 'storage_full'
  | 'rate_limited'
  | 'not_a_zip'
  | 'network'
  | 'interrupted'
  | 'build_failed';

export interface BugReportRequest {
  description: string;
  contacts?: Contact[];
  environment_survey?: EnvironmentSurvey;
  /** Upload the support pack to the relay after the report, privately. */
  include_pack?: boolean;
  screenshot_base64?: string;
  include_support_info?: boolean;
  debug_logs?: string;
}

export interface BugReportResponse {
  success: boolean;
  message: string;
  issue_url?: string;
  issue_number?: number;
  report_id?: number | null;
  pack_status?: PackStatus;
}

export interface BugReportListItem {
  id: number;
  description: string;
  status: 'submitted' | 'open' | 'closed' | 'not_planned' | 'failed';
  github_issue_number: number | null;
  github_issue_url: string | null;
  created_at: string;
  pack_status: PackStatus;
  pack_error: PackError | null;
  pack_bytes: number | null;
  pack_retry_available: boolean;
}

export interface BugReportListResponse {
  synced: boolean;
  reports: BugReportListItem[];
}

export const bugReportApi = {
  submit: (data: BugReportRequest) =>
    request<BugReportResponse>('/bug-report/submit', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  startLogging: () =>
    request<{ started: boolean; was_debug: boolean }>('/bug-report/start-logging', {
      method: 'POST',
    }),
  stopLogging: (wasDebug: boolean) =>
    request<{ logs: string }>(`/bug-report/stop-logging?was_debug=${wasDebug}`, {
      method: 'POST',
    }),

  listReports: () => request<BugReportListResponse>('/bug-report/reports'),
  environment: () => request<BugReportEnvironment>('/bug-report/environment'),
  retryPack: (reportId: number) =>
    request<{ pack_status: PackStatus }>(`/bug-report/reports/${reportId}/pack/retry`, {
      method: 'POST',
    }),
};

export interface McpStatus {
  desired_enabled: boolean;
  state: 'disabled' | 'starting' | 'ready' | 'stopping' | 'unavailable';
  reason: string | null;
  diagnostic_contract: number;
  skill_contract: number;
  registered_modules: string[];
}
export type McpPackageId = 'skill' | 'claude-desktop' | 'claude-code' | 'portable-plugin';
export interface McpPackageCatalog {
  package_version: string;
  packages: { id: McpPackageId; format: string; available: boolean; reason: string | null }[];
}
export const mcpApi = {
  status: () => request<McpStatus>('/integrations/mcp/status'),
  packages: () => request<McpPackageCatalog>('/integrations/mcp/packages'),
  connection: (keyId: number) => request<{ observed_at: string | null }>(`/integrations/mcp/keys/${keyId}/connection`),
  download: (id: McpPackageId) => fetchAuthorizedBlob(id === 'skill'
    ? `${API_BASE}/integrations/mcp/skill.zip` : `${API_BASE}/integrations/mcp/packages/${id}`),
};

// Macros API
export const macrosApi = {
  getMacros: () => request<Macro[]>('/macros/'),
  // Separate from getMacros() rather than an optional argument: getMacros is
  // passed by reference as a TanStack queryFn, and an optional parameter there
  // breaks its type inference (same reason getPrintersWithArchived exists).
  getMacrosForModel: (printerModel: string) =>
    request<Macro[]>('/macros/?printer_model=' + encodeURIComponent(printerModel)),
  getMacroMeta: () => request<MacroMeta>('/macros/meta'),
  getSwapProfiles: () => request<SwapProfile[]>('/macros/swap-profiles'),
  createMacro: (data: MacroCreate) => request<Macro>('/macros/', { method: 'POST', body: JSON.stringify(data) }),
  updateMacro: (id: number, data: MacroUpdate) => request<Macro>('/macros/' + id, { method: 'PATCH', body: JSON.stringify(data) }),
  deleteMacro: (id: number) => request<{ message: string }>('/macros/' + id, { method: 'DELETE' }),
  executeMacro: (macroId: number, printerId: number) =>
    request<MacroExecuteResponse>(`/macros/${macroId}/execute?printer_id=${printerId}`, { method: 'POST' }),
};
