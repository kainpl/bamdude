/**
 * Standalone Cam Wall at /camwall (upstream #2531).
 *
 * The wall inside the app is a toggle on the Printers page, so it had no URL —
 * it could not be bookmarked, linked, or pinned to a wall-mounted screen. This
 * page is that URL.
 *
 * Two modes:
 *   - signed in: the wall exactly as it was, on the ordinary printers API.
 *   - `?token=…`: a TV or Pi with no login. Every call is authenticated by a
 *     long-lived `camwall`-scoped token instead of a JWT — the printer list
 *     comes from the read-only kiosk feed (which serves neither serial number
 *     nor IP address, and never names the file being printed), and the tiles
 *     stream with the same token.
 *
 * URL parameters, each winning over what this browser remembers: `interval`
 * (seconds between snapshots), `status` (`off` / `compact` / `full`) and `size`
 * (`s` / `m` / `l` / `xl` — tiles per row).
 */
import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ApiError, api, type CamWallPrinter } from '../api/client';
import { CameraWall, type CameraWallStatus } from '../components/CameraWall';
import type { CameraTileStatusMode } from '../components/CameraTile';
import { saveCamWallControlsMode, savedCamWallControlsMode, type CamWallControlsMode } from '../components/camWallControls';
import { readStoredCardSize, storeCardSize } from '../utils/cardSize';
import { useFromAfar } from '../utils/fromAfar';
import { CAM_WALL_TILE_SIZE_KEY, DEFAULT_CAM_WALL_TILE_SIZE, camWallTileSizeFromParam } from '../utils/camWallTileSize';

// Same localStorage keys the in-app wall uses, so a kiosk started from a
// browser that had already tuned the wall inherits those settings.
const SNAPSHOT_SEC_KEY = 'camWallSnapshotSec';
const STATUS_MODE_KEY = 'camWallStatusMode';

const DEFAULT_SNAPSHOT_SEC = 10;

// A kiosk has no WebSocket to invalidate its queries, so it polls. Matched to
// the in-app wall's staleTime rather than something faster: nobody is
// interacting with a wall, and every tick is N printers' worth of state.
const KIOSK_POLL_MS = 5000;

const MIN_SNAPSHOT_SEC = 2;
const MAX_SNAPSHOT_SEC = 60;

function readNumber(key: string, fallback: number): number {
  const saved = parseInt(localStorage.getItem(key) || '', 10);
  return Number.isFinite(saved) && saved > 0 ? saved : fallback;
}

/** A URL parameter wins over localStorage, and is clamped to the same range the
 *  settings popover enforces. A kiosk browser is awkward to reach — you can't
 *  open devtools on a wall-mounted TV to set a localStorage key — so the URL is
 *  the only practical way to configure one. Out-of-range or unparseable values
 *  fall back rather than producing a wall nobody can fix from the same URL. */
function paramNumber(raw: string | null, min: number, max: number, fallback: number): number {
  const n = parseInt(raw ?? '', 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(Math.max(n, min), max);
}

export function CamWallPage() {
  const { t } = useTranslation();
  if (!useFromAfar()) return <CamWall />;
  return (
    <div className="flex min-h-screen items-center justify-center bg-black p-4">
      <p className="text-center text-sm text-white/70">{t('remote.camera.wall')}</p>
    </div>
  );
}

function CamWall() {
  const { t } = useTranslation();
  const [searchParams] = useSearchParams();
  const token = searchParams.get('token');
  const kiosk = token != null && token !== '';
  // Same value, read once for the state initialisers below (they run before
  // `kiosk` is in scope in source order, but not in execution order — kept
  // separate so the intent is explicit rather than relying on hoisting).
  const kioskFromUrl = kiosk;

  const [snapshotSec, setSnapshotSec] = useState(() =>
    paramNumber(
      searchParams.get('interval'),
      MIN_SNAPSHOT_SEC,
      MAX_SNAPSHOT_SEC,
      readNumber(SNAPSHOT_SEC_KEY, DEFAULT_SNAPSHOT_SEC),
    ),
  );
  const [statusMode, setStatusMode] = useState<CameraTileStatusMode>(() => {
    const fromUrl = searchParams.get('status');
    // 'full' is deliberately not selectable on a token wall: the kiosk feed does
    // not serve the print filename at all, so 'full' would render gaps — and the
    // whole point of withholding it is that a screen in a shared room never
    // names the part on the bed.
    if (fromUrl === 'off' || fromUrl === 'compact') return fromUrl;
    if (fromUrl === 'full' && !kioskFromUrl) return 'full';
    const saved = localStorage.getItem(STATUS_MODE_KEY);
    if (saved === 'off' || saved === 'compact' || (saved === 'full' && !kioskFromUrl)) return saved;
    // Compact is the right default for a passive display.
    return 'compact';
  });

  // `?size=` first — the only way to size a wall on a TV — then the size last
  // picked in this browser, then M.
  const [tileSize, setTileSize] = useState(() =>
    camWallTileSizeFromParam(searchParams.get('size'))
      ?? readStoredCardSize(CAM_WALL_TILE_SIZE_KEY, DEFAULT_CAM_WALL_TILE_SIZE),
  );
  // ⚠️ Written only when somebody PICKS a size here, never from an effect: a
  // size that came in by the URL must not replace the one this browser
  // remembers, and a kiosk writes nothing at all.
  const pickTileSize = (size: number) => {
    setTileSize(size);
    storeCardSize(CAM_WALL_TILE_SIZE_KEY, size);
  };
  // When a tile shows its pause / stop / light buttons (upstream #3479). A kiosk
  // wall has no buttons and writes nothing.
  const [controlsMode, setControlsMode] = useState<CamWallControlsMode>(savedCamWallControlsMode);
  const pickControlsMode = (mode: CamWallControlsMode) => {
    setControlsMode(mode);
    saveCamWallControlsMode(mode);
  };
  // The time format for the finish time, from the preferences any signed-in user may
  // read (the Printers page's own query, #1293) — not the full settings, which need
  // settings:read. A kiosk has no session to read them with.
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    enabled: !kiosk,
  });

  // Persist only on the signed-in wall. A kiosk's settings come from its URL, and
  // writing them back would let opening a kiosk link once silently overwrite the
  // wall preferences of whoever's browser it was opened in.
  // A write throws in a private window or when storage is full or blocked —
  // from an effect that would take the whole wall down with it.
  useEffect(() => {
    if (kiosk) return;
    try {
      localStorage.setItem(SNAPSHOT_SEC_KEY, String(snapshotSec));
    } catch {
      // Not remembered; the wall keeps the value for this visit.
    }
  }, [kiosk, snapshotSec]);
  useEffect(() => {
    if (kiosk) return;
    try {
      localStorage.setItem(STATUS_MODE_KEY, statusMode);
    } catch {
      // Not remembered; the wall keeps the value for this visit.
    }
  }, [kiosk, statusMode]);

  // Kiosk path: one token-authenticated call for the whole wall.
  const { data: kioskPrinters, error: kioskError } = useQuery({
    queryKey: ['camwallPrinters', token],
    queryFn: () => api.getCamWallPrinters(token!),
    enabled: kiosk,
    retry: (attempt, error) => !(error instanceof ApiError && (error.status === 401 || error.status === 403)) && attempt < 3,
    retryDelay: attempt => Math.min(30_000, 1000 * 2 ** attempt),
    refetchInterval: query => query.state.error instanceof ApiError && (query.state.error.status === 401 || query.state.error.status === 403)
      ? false : Math.min(30_000, KIOSK_POLL_MS * 2 ** Math.min(query.state.fetchFailureCount, 3)),
  });

  // Signed-in path: the ordinary printer list, unchanged. Disabled in kiosk
  // mode so an unauthenticated screen never fires a doomed 401.
  const { data: authedPrinters } = useQuery({
    queryKey: ['printers'],
    queryFn: api.getPrinters,
    enabled: !kiosk,
  });

  // The cameras that belong to no printer, on the same wall. Two feeds for
  // the same reason the printers have two: a kiosk has no session, and its
  // list is redacted — a name and a rotation, never a URL.
  const { data: kioskCameras } = useQuery({
    queryKey: ['camwallCameras', token],
    queryFn: () => api.getCamWallCameras(token!),
    enabled: kiosk,
    retry: (attempt, error) => !(error instanceof ApiError && (error.status === 401 || error.status === 403)) && attempt < 3,
    retryDelay: attempt => Math.min(30_000, 1000 * 2 ** attempt),
    refetchInterval: query => query.state.error instanceof ApiError && (query.state.error.status === 401 || query.state.error.status === 403)
      ? false : Math.min(30_000, KIOSK_POLL_MS * 2 ** Math.min(query.state.fetchFailureCount, 3)),
  });
  const { data: authedCameras } = useQuery({
    queryKey: ['cameras'],
    queryFn: api.getCameras,
    enabled: !kiosk,
  });

  const printers = kiosk ? (kioskPrinters ?? []) : (authedPrinters ?? []);
  const cameras = kiosk
    ? (kioskCameras ?? [])
    : (authedCameras ?? []).filter((camera) => camera.enabled);

  // In kiosk mode the statuses arrive with the list, so hand them to the wall
  // rather than letting it run its own per-printer JWT queries.
  const statusOverride = useMemo(() => {
    if (!kiosk) return undefined;
    const map = new Map<number, CameraWallStatus | undefined>();
    (kioskPrinters ?? []).forEach((p) => map.set(p.id, p));
    return map;
  }, [kiosk, kioskPrinters]);

  useEffect(() => {
    document.title = t('camWall.pageTitle');
  }, [t]);

  if (kiosk && kioskError) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-bambu-dark p-8 text-center">
        <p className="max-w-md text-sm text-bambu-gray">{t(kioskError instanceof ApiError && (kioskError.status === 401 || kioskError.status === 403) ? 'camWall.tokenRejected' : 'camWall.temporarilyUnavailable')}</p>
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-bambu-dark p-4">
      <CameraWall
        printers={printers}
        cameras={cameras}
        snapshotIntervalSec={snapshotSec}
        statusMode={statusMode}
        onChangeSnapshotIntervalSec={setSnapshotSec}
        onChangeStatusMode={setStatusMode}
        statusOverride={statusOverride}
        streamToken={kiosk ? (token ?? undefined) : undefined}
        // A passive display has nobody standing at it, and its settings come
        // from the URL rather than this browser's localStorage.
        hideSettings={kiosk}
        tileSize={tileSize}
        // This page has no toolbar: the size is picked in the wall's settings.
        onChangeTileSize={kiosk ? undefined : pickTileSize}
        // A kiosk remains passive. An authenticated standalone wall delegates
        // the established M-card popup to PrintersPage, which owns all of that
        // card's data and actions instead of duplicating it here.
        onOpenPrinterCard={
          kiosk
            ? undefined
            : (printerId) => {
                window.location.assign(`/?view=camwall&expandPrinter=${printerId}`);
              }
        }
        // Pause / stop / light on the tiles: never on a kiosk (its token is read-only);
        // the tile asks printers:control itself.
        showControls={!kiosk}
        controlsMode={controlsMode}
        onChangeControlsMode={kiosk ? undefined : pickControlsMode}
        timeFormat={settings?.time_format || 'system'}
      />
    </div>
  );
}

export type { CamWallPrinter };
