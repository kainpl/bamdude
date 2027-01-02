import { useState, useEffect, useMemo, useRef, useCallback } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { X, RefreshCw, AlertTriangle, Maximize2, Minimize2, GripVertical, WifiOff, ZoomIn, ZoomOut, Fullscreen, Minimize, Stethoscope } from 'lucide-react';
import { api, withStreamToken } from '../api/client';
import { useToast } from '../contexts/ToastContext';
import { useAuth } from '../contexts/AuthContext';
import { ChamberLight } from './icons/ChamberLight';
import { SkipObjectsModal, SkipObjectsIcon } from './SkipObjectsModal';
import { CameraDiagnoseModal } from './CameraDiagnoseModal';
import { CameraSnapshotImage } from './CameraSnapshotImage';
import { sourceKey, streamPath, type CameraSource } from '../utils/cameraSource';
import { useCameraLiveBudget } from '../hooks/useCameraLiveBudget';
import { useCameraImageRef } from '../hooks/useCameraImageRef';
import { STREAM_STRIKES, strikesAfter, useViewerId } from '../hooks/useCameraStreamRecovery';
import { useStreamStop } from '../hooks/useStreamStop';
import { containLimits, fillStyle, useRotatedBox } from '../hooks/useRotatedFit';
import { REMOTE_PICTURE_MS, useFromAfar } from '../utils/fromAfar';
import {
  currentViewport, defaultCameraWindow, draggedCameraWindow, resizedCameraWindow, restoredCameraWindow,
  type CameraWindowState,
} from '../utils/cameraWindowPlacement';

interface EmbeddedCameraViewerProps {
  /** A printer's camera, or a camera that belongs to a place. Everything the
   *  window DOES — drag, resize, reconnect, stall detection, snapshot mode —
   *  is the same for both; only a printer also has a status, a chamber light,
   *  skip-objects and diagnostics beside the picture. */
  source: CameraSource;
  name: string;
  onClose: () => void;
}

const STORAGE_KEY_PREFIX = 'embeddedCameraState_';
const MAX_RECONNECT_ATTEMPTS = 5;
const INITIAL_RECONNECT_DELAY = 2000;
const MAX_RECONNECT_DELAY = 30000;
const STALL_CHECK_INTERVAL = 5000;
/** How long the tab may stay hidden before the window lets its stream go.
 *  The window is on every page of the app, so a tab forgotten in the
 *  background would otherwise hold a stream — and behind it the printer's one
 *  camera connection and the chamber-light lease — until the browser closes.
 *  Long enough that looking something up in another tab restarts nothing. */
export const CAMERA_HIDDEN_RELEASE_MS = 5 * 60_000;

/** True once the page has been hidden for `ms` in one stretch; false again the
 *  moment it is shown. A page that is ALREADY hidden when this mounts — the
 *  window is restored from storage in a tab opened in the background — starts
 *  true: a tab nobody has looked at yet opens no stream, and gets its camera
 *  when it is first shown. */
function useHiddenFor(ms: number): boolean {
  const [hiddenLong, setHiddenLong] = useState(() => document.hidden);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const update = () => {
      clearTimeout(timer);
      if (document.hidden) timer = setTimeout(() => setHiddenLong(true), ms);
      else setHiddenLong(false);
    };
    update();
    document.addEventListener('visibilitychange', update);
    return () => {
      clearTimeout(timer);
      document.removeEventListener('visibilitychange', update);
    };
  }, [ms]);
  return hiddenLong;
}


export function EmbeddedCameraViewer({ source: sourceProp, name, onClose }: EmbeddedCameraViewerProps) {
  // Pinned to its two values: the caller builds the descriptor inline, so the
  // prop is a new object on every render and an effect that depends on it
  // would restart the stream each time the page re-renders.
  const source = useMemo(
    () => ({ kind: sourceProp.kind, id: sourceProp.id }),
    [sourceProp.kind, sourceProp.id],
  );
  // A standalone camera has no printer behind it, so every printer-only query,
  // control and modal below is gated on this rather than on a magic id.
  const isPrinter = source.kind === 'printer';
  const printerId = isPrinter ? source.id : 0;
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();

  // Per-source storage key: a camera's window position is its own, not the
  // position of whatever printer happens to share its id.
  const storageKey = `${STORAGE_KEY_PREFIX}${sourceKey(source)}`;

  // Load saved state or use defaults. Either way the window starts where it
  // can be seen and grabbed: on screen — a phone is narrower than the desktop
  // default — and below the fixed compact header (`--app-top`).
  const loadState = (): CameraWindowState => {
    const viewport = currentViewport();
    try {
      const saved = localStorage.getItem(storageKey);
      if (saved) return restoredCameraWindow(JSON.parse(saved), viewport);
    } catch {
      // Ignore parse errors
    }
    return defaultCameraWindow(viewport);
  };

  const [state, setState] = useState<CameraWindowState>(loadState);
  const [isDragging, setIsDragging] = useState(false);
  const [isResizing, setIsResizing] = useState(false);
  const [dragOffset, setDragOffset] = useState({ x: 0, y: 0 });
  const [isMinimized, setIsMinimized] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [zoomLevel, setZoomLevel] = useState(1);
  const [panOffset, setPanOffset] = useState({ x: 0, y: 0 });
  const [isPanning, setIsPanning] = useState(false);
  const [panStart, setPanStart] = useState({ x: 0, y: 0 });
  const [lastTouchDistance, setLastTouchDistance] = useState<number | null>(null);
  const [lastTouchCenter, setLastTouchCenter] = useState<{ x: number; y: number } | null>(null);

  // Stream state
  const [streamError, setStreamError] = useState(false);
  const [streamLoading, setStreamLoading] = useState(true);
  const [imageKey, setImageKey] = useState(Date.now());
  const [reconnectAttempts, setReconnectAttempts] = useState(0);
  const [isReconnecting, setIsReconnecting] = useState(false);
  const [reconnectCountdown, setReconnectCountdown] = useState(0);

  const containerRef = useRef<HTMLDivElement>(null);
  // Released like a minimised window: the img goes, and the hook that owns its
  // src closes the connection. The slot in the live budget goes back as well.
  const released = useHiddenFor(CAMERA_HIDDEN_RELEASE_MS);
  const fromAfar = useFromAfar();
  const { granted, ready, protocol, limit } = useCameraLiveBudget(isMinimized || released || fromAfar ? 0 : 1);
  const isLive = granted > 0;
  // One id per stream opened: the status read below asks about THIS viewer,
  // because the upstream is shared with every other view of the camera.
  const viewerId = useViewerId(imageKey);
  const sendStop = useStreamStop(source, viewerId, isLive);
  const streamUrl = withStreamToken(streamPath(source, 15, imageKey, viewerId));
  const { attachImage } = useCameraImageRef(streamUrl);
  const reconnectTimerRef = useRef<NodeJS.Timeout | null>(null);
  const countdownIntervalRef = useRef<NodeJS.Timeout | null>(null);
  const stallCheckIntervalRef = useRef<NodeJS.Timeout | null>(null);
  // Bad status reads in a row. One is a blip while the shared upstream starts
  // or changes hands (upstream #2521) — and this window's own reconnect is
  // such a hand-over for everybody else watching the camera.
  const stallStrikesRef = useRef(0);

  const [showSkipObjectsModal, setShowSkipObjectsModal] = useState(false);
  // Camera diagnostic modal — opens from both the always-visible
  // stethoscope icon in the control bar AND the error-state Diagnose
  // button. Cuts off the "user opens a 'camera broken' ticket → wait
  // → triage" loop at the user's screen (upstream Bambuddy #1395
  // follow-up).
  const [showDiagnoseModal, setShowDiagnoseModal] = useState(false);

  // Fetch printer info
  const { data: printer } = useQuery({
    queryKey: ['printer', printerId],
    queryFn: () => api.getPrinter(printerId),
    enabled: isPrinter && printerId > 0,
  });

  // A camera turned sideways is laid out in the video area's sides swapped,
  // or it is cut off in a wide window and boxed in a tall one. The area is
  // gone while the window is minimized; the hook picks it up on restore.
  const rotation = printer?.camera_rotation || 0;
  const { boxRef: videoAreaRef, box: videoArea } = useRotatedBox(rotation);

  // Fetch printer status for light toggle and skip objects
  const { data: status } = useQuery({
    queryKey: ['printerStatus', printerId],
    queryFn: () => api.getPrinterStatus(printerId),
    refetchInterval: 30000,
    enabled: isPrinter && printerId > 0,
  });

  // Chamber light mutation with optimistic update
  const chamberLightMutation = useMutation({
    mutationFn: (on: boolean) => api.setChamberLight(printerId, on),
    onMutate: async (on) => {
      await queryClient.cancelQueries({ queryKey: ['printerStatus', printerId] });
      const previousStatus = queryClient.getQueryData(['printerStatus', printerId]);
      queryClient.setQueryData(['printerStatus', printerId], (old: typeof status) => ({
        ...old,
        chamber_light: on,
      }));
      return { previousStatus };
    },
    onSuccess: (_, on) => {
      showToast(t(on ? 'camera.chamberLightTurnedOn' : 'camera.chamberLightTurnedOff'));
    },
    onError: (error: Error, _, context) => {
      if (context?.previousStatus) {
        queryClient.setQueryData(['printerStatus', printerId], context.previousStatus);
      }
      showToast(error.message || t('printers.toast.failedToControlChamberLight'), 'error');
    },
  });

  const isPrintingWithObjects =
    (status?.state === 'RUNNING' || status?.state === 'PAUSE')
    && (status?.printable_objects_count ?? 0) >= 2
    && (status?.skip_objects_supported ?? false);

  // The viewport changes under an open window: a phone is turned, a desktop
  // window is narrowed across the compact-header breakpoint. The window is put
  // back where it can be seen and grabbed by the same rule that restores a
  // saved one. `--app-top` is published by Layout AFTER the resize event (a
  // layout effect of its own re-render), so its change is watched as well.
  useEffect(() => {
    const refit = () => setState((prev) => {
      const next = restoredCameraWindow(prev, currentViewport());
      return next.x === prev.x && next.y === prev.y && next.width === prev.width && next.height === prev.height
        ? prev
        : next;
    });
    window.addEventListener('resize', refit);
    window.addEventListener('orientationchange', refit);
    const header = new MutationObserver(refit);
    header.observe(document.documentElement, { attributes: true, attributeFilter: ['style'] });
    return () => {
      window.removeEventListener('resize', refit);
      window.removeEventListener('orientationchange', refit);
      header.disconnect();
    };
  }, []);

  // Save state to localStorage (printer-specific)
  useEffect(() => {
    const saveTimeout = setTimeout(() => {
      localStorage.setItem(storageKey, JSON.stringify(state));
    }, 500);
    return () => clearTimeout(saveTimeout);
  }, [state, storageKey]);

  // Cleanup on unmount
  const stopSentRef = useRef(false);
  useEffect(() => {
    stopSentRef.current = false;

    // For a standalone camera too: with other viewers attached the server
    // skips the stop, so the window that closes may always say so.
    const sendStopOnce = () => {
      if (!stopSentRef.current) {
        stopSentRef.current = true;
        sendStop();
      }
    };

    return () => {
      sendStopOnce();
      if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
      if (countdownIntervalRef.current) clearInterval(countdownIntervalRef.current);
      if (stallCheckIntervalRef.current) clearInterval(stallCheckIntervalRef.current);
    };
  }, [sendStop]);

  useEffect(() => {
    if (isLive) return;
    if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
    if (countdownIntervalRef.current) clearInterval(countdownIntervalRef.current);
    setIsReconnecting(false);
    setStreamError(false);
  }, [isLive]);

  // Auto-hide loading after timeout
  useEffect(() => {
    if (streamLoading) {
      const timer = setTimeout(() => setStreamLoading(false), 3000);
      return () => clearTimeout(timer);
    }
  }, [streamLoading, imageKey]);

  // Auto-reconnect logic
  const attemptReconnect = useCallback(() => {
    if (reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      setIsReconnecting(false);
      setStreamError(true);
      return;
    }

    const delay = Math.min(
      INITIAL_RECONNECT_DELAY * Math.pow(2, reconnectAttempts),
      MAX_RECONNECT_DELAY
    );

    setIsReconnecting(true);
    setReconnectCountdown(Math.ceil(delay / 1000));

    countdownIntervalRef.current = setInterval(() => {
      setReconnectCountdown((prev) => {
        if (prev <= 1) {
          if (countdownIntervalRef.current) clearInterval(countdownIntervalRef.current);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);

    reconnectTimerRef.current = setTimeout(() => {
      setReconnectAttempts((prev) => prev + 1);
      setIsReconnecting(false);
      setStreamLoading(true);
      setStreamError(false);
      setImageKey(Date.now());
    }, delay);
  }, [reconnectAttempts]);

  // Stall detection
  useEffect(() => {
    if (streamLoading || isReconnecting || !isLive) {
      if (stallCheckIntervalRef.current) {
        clearInterval(stallCheckIntervalRef.current);
        stallCheckIntervalRef.current = null;
      }
      return;
    }

    let cancelled = false;
    // A freshly loaded stream does not inherit strikes from the one before it.
    stallStrikesRef.current = 0;
    stallCheckIntervalRef.current = setInterval(async () => {
      try {
        const status = await api.getCameraSourceStatus(source, viewerId);
        if (cancelled) return;
        const bad = status.stalled || (!status.active && !streamError) || status.viewer_attached === false;
        stallStrikesRef.current = strikesAfter(stallStrikesRef.current, bad);
        if (stallStrikesRef.current >= STREAM_STRIKES) {
          stallStrikesRef.current = 0;
          if (stallCheckIntervalRef.current) {
            clearInterval(stallCheckIntervalRef.current);
            stallCheckIntervalRef.current = null;
          }
          setStreamLoading(false);
          attemptReconnect();
        }
      } catch {
        // Ignore errors
      }
    }, STALL_CHECK_INTERVAL);

    return () => {
      cancelled = true;
      if (stallCheckIntervalRef.current) {
        clearInterval(stallCheckIntervalRef.current);
        stallCheckIntervalRef.current = null;
      }
    };
  }, [streamLoading, streamError, isReconnecting, isLive, source, viewerId, attemptReconnect]);

  // Fullscreen change listener
  useEffect(() => {
    const handleFullscreenChange = () => {
      const nowFullscreen = !!document.fullscreenElement;
      setIsFullscreen(nowFullscreen);
      // Reset zoom and pan when exiting fullscreen
      if (!nowFullscreen) {
        setZoomLevel(1);
        setPanOffset({ x: 0, y: 0 });
      }
    };
    document.addEventListener('fullscreenchange', handleFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
  }, []);

  const toggleFullscreen = () => {
    if (!containerRef.current) return;
    if (document.fullscreenElement) {
      document.exitFullscreen();
    } else {
      containerRef.current.requestFullscreen();
    }
  };

  const handleZoomIn = () => {
    setZoomLevel(prev => Math.min(prev + 0.5, 4));
  };

  const handleZoomOut = () => {
    setZoomLevel(prev => {
      const newZoom = Math.max(prev - 0.5, 1);
      if (newZoom === 1) setPanOffset({ x: 0, y: 0 });
      return newZoom;
    });
  };

  const handleWheel = (e: React.WheelEvent) => {
    e.preventDefault();
    if (e.deltaY < 0) {
      handleZoomIn();
    } else {
      handleZoomOut();
    }
  };

  const handleImageMouseDown = (e: React.MouseEvent) => {
    if (zoomLevel > 1) {
      e.preventDefault();
      setIsPanning(true);
      setPanStart({ x: e.clientX - panOffset.x, y: e.clientY - panOffset.y });
    }
  };

  // Calculate max pan based on container size and zoom level
  const getMaxPan = useCallback(() => {
    if (!containerRef.current) {
      return { x: 200, y: 150 };
    }
    const container = containerRef.current.getBoundingClientRect();
    // Allow panning up to half the zoomed overflow in each direction
    const maxX = (container.width * (zoomLevel - 1)) / 2;
    const maxY = (container.height * (zoomLevel - 1)) / 2;
    return { x: Math.max(50, maxX), y: Math.max(50, maxY) };
  }, [zoomLevel]);

  const handleImageMouseMove = (e: React.MouseEvent) => {
    if (isPanning && zoomLevel > 1) {
      const newX = e.clientX - panStart.x;
      const newY = e.clientY - panStart.y;
      const maxPan = getMaxPan();
      setPanOffset({
        x: Math.max(-maxPan.x, Math.min(maxPan.x, newX)),
        y: Math.max(-maxPan.y, Math.min(maxPan.y, newY)),
      });
    }
  };

  const handleImageMouseUp = () => {
    setIsPanning(false);
  };

  // Touch event handlers for mobile
  const getTouchDistance = (touches: React.TouchList) => {
    if (touches.length < 2) return 0;
    const dx = touches[0].clientX - touches[1].clientX;
    const dy = touches[0].clientY - touches[1].clientY;
    return Math.sqrt(dx * dx + dy * dy);
  };

  const getTouchCenter = (touches: React.TouchList) => {
    if (touches.length < 2) {
      return { x: touches[0].clientX, y: touches[0].clientY };
    }
    return {
      x: (touches[0].clientX + touches[1].clientX) / 2,
      y: (touches[0].clientY + touches[1].clientY) / 2,
    };
  };

  const handleTouchStart = (e: React.TouchEvent) => {
    if (e.touches.length === 2) {
      // Pinch gesture start
      e.preventDefault();
      setLastTouchDistance(getTouchDistance(e.touches));
      setLastTouchCenter(getTouchCenter(e.touches));
    } else if (e.touches.length === 1 && zoomLevel > 1) {
      // Single touch pan start
      e.preventDefault();
      setIsPanning(true);
      setPanStart({
        x: e.touches[0].clientX - panOffset.x,
        y: e.touches[0].clientY - panOffset.y,
      });
    }
  };

  const handleTouchMove = (e: React.TouchEvent) => {
    if (e.touches.length === 2 && lastTouchDistance !== null) {
      // Pinch gesture
      e.preventDefault();
      const newDistance = getTouchDistance(e.touches);
      const scale = newDistance / lastTouchDistance;

      setZoomLevel(prev => {
        const newZoom = Math.max(1, Math.min(4, prev * scale));
        if (newZoom === 1) {
          setPanOffset({ x: 0, y: 0 });
        }
        return newZoom;
      });

      setLastTouchDistance(newDistance);

      // Also handle pan during pinch
      const newCenter = getTouchCenter(e.touches);
      if (lastTouchCenter) {
        const maxPan = getMaxPan();
        setPanOffset(prev => ({
          x: Math.max(-maxPan.x, Math.min(maxPan.x, prev.x + (newCenter.x - lastTouchCenter.x))),
          y: Math.max(-maxPan.y, Math.min(maxPan.y, prev.y + (newCenter.y - lastTouchCenter.y))),
        }));
      }
      setLastTouchCenter(newCenter);
    } else if (e.touches.length === 1 && isPanning && zoomLevel > 1) {
      // Single touch pan
      e.preventDefault();
      const newX = e.touches[0].clientX - panStart.x;
      const newY = e.touches[0].clientY - panStart.y;
      const maxPan = getMaxPan();
      setPanOffset({
        x: Math.max(-maxPan.x, Math.min(maxPan.x, newX)),
        y: Math.max(-maxPan.y, Math.min(maxPan.y, newY)),
      });
    }
  };

  const handleTouchEnd = (e: React.TouchEvent) => {
    if (e.touches.length < 2) {
      setLastTouchDistance(null);
      setLastTouchCenter(null);
    }
    if (e.touches.length === 0) {
      setIsPanning(false);
    }
  };

  const resetZoom = () => {
    setZoomLevel(1);
    setPanOffset({ x: 0, y: 0 });
  };

  const handleStreamError = () => {
    setStreamLoading(false);
    if (reconnectAttempts < MAX_RECONNECT_ATTEMPTS) {
      attemptReconnect();
    } else {
      setStreamError(true);
    }
  };

  const handleStreamLoad = () => {
    setStreamLoading(false);
    setStreamError(false);
    setReconnectAttempts(0);
    setIsReconnecting(false);
    if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
    if (countdownIntervalRef.current) clearInterval(countdownIntervalRef.current);
  };

  const refresh = () => {
    setStreamLoading(true);
    setStreamError(false);
    setReconnectAttempts(0);
    setIsReconnecting(false);
    if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
    if (countdownIntervalRef.current) clearInterval(countdownIntervalRef.current);

    sendStop();

    setImageKey((previous) => previous + 1);
  };

  // Drag handlers
  const handleMouseDown = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest('.no-drag')) return;
    setIsDragging(true);
    setDragOffset({
      x: e.clientX - state.x,
      y: e.clientY - state.y,
    });
  };

  const handleDragTouchStart = (e: React.TouchEvent) => {
    if ((e.target as HTMLElement).closest('.no-drag')) return;
    const touch = e.touches[0];
    setIsDragging(true);
    setDragOffset({
      x: touch.clientX - state.x,
      y: touch.clientY - state.y,
    });
  };

  // Resize handlers
  const handleResizeMouseDown = (e: React.MouseEvent) => {
    e.stopPropagation();
    setIsResizing(true);
  };

  const handleResizeTouchStart = (e: React.TouchEvent) => {
    e.stopPropagation();
    setIsResizing(true);
  };

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      if (isDragging) {
        setState((prev) => ({
          ...prev,
          ...draggedCameraWindow(e.clientX - dragOffset.x, e.clientY - dragOffset.y, prev, currentViewport()),
        }));
      } else if (isResizing) {
        // The same rules a drag and a restore obey: the header line, the
        // edges of the screen, the smallest and the largest window.
        setState((prev) => resizedCameraWindow(prev, { x: e.clientX, y: e.clientY }, currentViewport()));
      }
    };

    const handleTouchMove = (e: TouchEvent) => {
      if (!isDragging && !isResizing) return;
      e.preventDefault();
      const touch = e.touches[0];
      if (isDragging) {
        setState((prev) => ({
          ...prev,
          ...draggedCameraWindow(touch.clientX - dragOffset.x, touch.clientY - dragOffset.y, prev, currentViewport()),
        }));
      } else if (isResizing) {
        setState((prev) => resizedCameraWindow(prev, { x: touch.clientX, y: touch.clientY }, currentViewport()));
      }
    };

    const handleMouseUp = () => {
      setIsDragging(false);
      setIsResizing(false);
    };

    if (isDragging || isResizing) {
      document.addEventListener('mousemove', handleMouseMove);
      document.addEventListener('mouseup', handleMouseUp);
      document.addEventListener('touchmove', handleTouchMove, { passive: false });
      document.addEventListener('touchend', handleMouseUp);
      document.addEventListener('touchcancel', handleMouseUp);
      return () => {
        document.removeEventListener('mousemove', handleMouseMove);
        document.removeEventListener('mouseup', handleMouseUp);
        document.removeEventListener('touchmove', handleTouchMove);
        document.removeEventListener('touchend', handleMouseUp);
        document.removeEventListener('touchcancel', handleMouseUp);
      };
    }
  }, [isDragging, isResizing, dragOffset]);



  return (
    // Fullscreen paints one step below the modal layer (Modal.tsx: z = 50 +
    // stack position), never above it: a dialog raised from the viewer's own
    // header must be visible, and while it is open the viewer — inside #root —
    // is inert anyway. z-[100] used to bury that dialog under the video.
    // not-a-modal: viewer
    <div
      ref={containerRef}
      className={`${isFullscreen ? 'fixed inset-0 z-[49]' : 'fixed z-40 rounded-lg shadow-2xl border border-bambu-dark-tertiary'} bg-bambu-dark-secondary overflow-hidden`}
      style={isFullscreen ? undefined : {
        left: state.x,
        top: state.y,
        width: isMinimized ? 200 : state.width,
        height: isMinimized ? 40 : state.height,
        cursor: isDragging ? 'grabbing' : 'default',
      }}
    >
      {/* Header */}
      <div
        className="flex items-center justify-between px-3 py-2 bg-bambu-dark border-b border-bambu-dark-tertiary cursor-grab active:cursor-grabbing"
        onMouseDown={handleMouseDown}
        onTouchStart={handleDragTouchStart}
      >
        <div className="flex items-center gap-2 text-sm text-white truncate">
          <GripVertical className="w-4 h-4 text-bambu-gray flex-shrink-0" />
          <span className="truncate">{printer?.name || name}</span>
        </div>
        <div className="flex items-center gap-1 no-drag">
          <button
            onClick={() => chamberLightMutation.mutate(!status?.chamber_light)}
            disabled={!status?.connected || chamberLightMutation.isPending || !hasPermission('printers:control')}
            className={`p-1 rounded disabled:opacity-50 ${status?.chamber_light ? 'bg-yellow-500/20 hover:bg-yellow-500/30' : 'hover:bg-bambu-dark-tertiary'}`}
            aria-label={!hasPermission('printers:control') ? t('printers.permission.noControl') : t('camera.chamberLight')} data-hint={!hasPermission('printers:control') ? t('printers.permission.noControl') : t('camera.chamberLight')}
          >
            <ChamberLight on={status?.chamber_light ?? false} className="w-3.5 h-3.5" />
          </button>
          <button
            onClick={() => setShowSkipObjectsModal(true)}
            disabled={!isPrintingWithObjects || !hasPermission('printers:control')}
            className={`p-1 rounded disabled:opacity-50 ${isPrintingWithObjects && hasPermission('printers:control') ? 'hover:bg-bambu-dark-tertiary' : ''}`}
            aria-label={
              !hasPermission('printers:control')
                ? t('printers.permission.noControl')
                : !isPrintingWithObjects
                  ? t('printers.skipObjects.onlyWhilePrinting')
                  : t('printers.skipObjects.tooltip')
            } data-hint={
              !hasPermission('printers:control')
                ? t('printers.permission.noControl')
                : !isPrintingWithObjects
                  ? t('printers.skipObjects.onlyWhilePrinting')
                  : t('printers.skipObjects.tooltip')
            }
          >
            <SkipObjectsIcon className="w-3.5 h-3.5 text-bambu-gray" />
          </button>
          {!fromAfar && <button
            onClick={refresh}
            disabled={streamLoading || isReconnecting}
            className="p-1 hover:bg-bambu-dark-tertiary rounded disabled:opacity-50"
            aria-label={t('embeddedCameraViewer.refreshStream')} data-hint={t('embeddedCameraViewer.refreshStream')}
          >
            <RefreshCw className={`w-3.5 h-3.5 text-bambu-gray ${streamLoading ? 'animate-spin' : ''}`} />
          </button>}
          <button
            onClick={() => setShowDiagnoseModal(true)}
            className="p-1 hover:bg-bambu-dark-tertiary rounded"
            aria-label={t('camera.diagnose.button')} data-hint={t('camera.diagnose.button')}
          >
            <Stethoscope className="w-3.5 h-3.5 text-bambu-gray" />
          </button>
          <button
            onClick={toggleFullscreen}
            className="p-1 hover:bg-bambu-dark-tertiary rounded"
            aria-label={isFullscreen ? t('embeddedCameraViewer.exitFullscreen') : t('embeddedCameraViewer.fullscreen')} data-hint={isFullscreen ? t('embeddedCameraViewer.exitFullscreen') : t('embeddedCameraViewer.fullscreen')}
          >
            {isFullscreen ? (
              <Minimize className="w-3.5 h-3.5 text-bambu-gray" />
            ) : (
              <Fullscreen className="w-3.5 h-3.5 text-bambu-gray" />
            )}
          </button>
          <button
            onClick={() => setIsMinimized(!isMinimized)}
            className="p-1 hover:bg-bambu-dark-tertiary rounded"
            aria-label={isMinimized ? t('embeddedCameraViewer.expand') : t('embeddedCameraViewer.minimize')} data-hint={isMinimized ? t('embeddedCameraViewer.expand') : t('embeddedCameraViewer.minimize')}
          >
            {isMinimized ? (
              <Maximize2 className="w-3.5 h-3.5 text-bambu-gray" />
            ) : (
              <Minimize2 className="w-3.5 h-3.5 text-bambu-gray" />
            )}
          </button>
          <button
            onClick={onClose}
            className="p-1 hover:bg-red-500/20 rounded"
            aria-label={t('embeddedCameraViewer.close')} data-hint={t('embeddedCameraViewer.close')}
          >
            <X className="w-3.5 h-3.5 text-bambu-gray hover:text-red-600 dark:hover:text-red-400" />
          </button>
        </div>
      </div>

      {/* Video area */}
      {!isMinimized && (
        <div
          ref={videoAreaRef}
          className={`relative w-full bg-black flex items-center justify-center overflow-hidden ${isFullscreen ? 'h-[calc(100%-40px)]' : 'h-[calc(100%-40px)]'}`}
          onWheel={handleWheel}
          onMouseMove={handleImageMouseMove}
          onMouseUp={handleImageMouseUp}
          onMouseLeave={handleImageMouseUp}
          onTouchStart={handleTouchStart}
          onTouchMove={handleTouchMove}
          onTouchEnd={handleTouchEnd}
          style={{ touchAction: 'none' }}
        >
          {isLive && streamLoading && !isReconnecting && (
            <div className="absolute inset-0 flex items-center justify-center bg-black/50 z-10">
              <RefreshCw className="w-6 h-6 text-bambu-gray animate-spin" />
            </div>
          )}
          {isLive && isReconnecting && (
            <div className="absolute inset-0 flex items-center justify-center bg-black/80 z-10">
              <div className="text-center p-2">
                <WifiOff className="w-6 h-6 text-orange-600 dark:text-orange-400 mx-auto mb-2" />
                <p className="text-xs text-bambu-gray">
                  {t('embeddedCameraViewer.reconnectingIn', { countdown: reconnectCountdown })}
                </p>
              </div>
            </div>
          )}
          {isLive && streamError && !isReconnecting && (
            <div className="absolute inset-0 flex items-center justify-center bg-black z-10">
              <div className="text-center p-2">
                <AlertTriangle className="w-6 h-6 text-orange-600 dark:text-orange-400 mx-auto mb-2" />
                <p className="text-xs text-bambu-gray mb-2">{t('camera.unavailable')}</p>
                <div className="flex gap-2 justify-center">
                  <button
                    onClick={refresh}
                    className="px-2 py-1 text-xs bg-bambu-green text-white rounded hover:bg-bambu-green/80"
                  >
                    {t('camera.retry')}
                  </button>
                  <button
                    onClick={() => setShowDiagnoseModal(true)}
                    className="px-2 py-1 text-xs bg-bambu-dark border border-bambu-dark-tertiary text-bambu-gray hover:text-white rounded transition-colors"
                  >
                    {t('camera.diagnose.button')}
                  </button>
                </div>
              </div>
            </div>
          )}
          {isLive ? <img
            ref={attachImage}
            key={imageKey}
            alt={t('camera.cameraStream')}
            className="max-w-full max-h-full object-contain select-none"
            style={{
              transform: `scale(${zoomLevel}) translate(${panOffset.x / zoomLevel}px, ${panOffset.y / zoomLevel}px) rotate(${rotation}deg)`,
              ...containLimits(videoArea, rotation),
              cursor: zoomLevel > 1 ? (isPanning ? 'grabbing' : 'grab') : 'default',
            }}
            onError={handleStreamError}
            onLoad={handleStreamLoad}
            onMouseDown={handleImageMouseDown}
            draggable={false}
          /> : released ? (
            <p className="px-3 text-center text-xs text-bambu-gray">{t('embeddedCameraViewer.pausedHidden')}</p>
          ) : ready ? <>
            <div
              className="absolute inset-0"
              style={{ cursor: zoomLevel > 1 ? (isPanning ? 'grabbing' : 'grab') : 'default' }}
              onMouseDown={handleImageMouseDown}
            >
              <CameraSnapshotImage source={source} name={name} intervalMs={fromAfar ? REMOTE_PICTURE_MS : 5000}
                style={fillStyle(videoArea, rotation, `scale(${zoomLevel}) translate(${panOffset.x / zoomLevel}px, ${panOffset.y / zoomLevel}px)`)} />
            </div>
            <span className="absolute top-1 left-1 right-1 bg-black/70 px-2 py-1 text-xs text-white">
              {fromAfar ? t('remote.camera.pictures', { seconds: REMOTE_PICTURE_MS / 1000 }) : t('printers.camWall.transportLimit', { protocol: protocol === 'unknown' ? t('printers.camWall.transportUnknown') : protocol, limit })}
            </span>
          </> : null}

          {/* Zoom controls */}
          <div className="absolute bottom-2 left-2 flex items-center gap-1 bg-black/60 rounded px-1.5 py-1 no-drag">
            <button
              onClick={handleZoomOut}
              disabled={zoomLevel <= 1}
              className="p-1 hover:bg-white/10 rounded disabled:opacity-30"
              aria-label={t('embeddedCameraViewer.zoomOut')} data-hint={t('embeddedCameraViewer.zoomOut')}
            >
              <ZoomOut className="w-3.5 h-3.5 text-white" />
            </button>
            <button
              onClick={resetZoom}
              className="px-1.5 py-0.5 text-xs text-white hover:bg-white/10 rounded min-w-[32px]"
              data-hint={t('embeddedCameraViewer.resetZoom')}
            >
              {Math.round(zoomLevel * 100)}%
            </button>
            <button
              onClick={handleZoomIn}
              disabled={zoomLevel >= 4}
              className="p-1 hover:bg-white/10 rounded disabled:opacity-30"
              aria-label={t('embeddedCameraViewer.zoomIn')} data-hint={t('embeddedCameraViewer.zoomIn')}
            >
              <ZoomIn className="w-3.5 h-3.5 text-white" />
            </button>
          </div>

          {/* Resize handle - hide in fullscreen */}
          {!isFullscreen && (
            <div
              className="absolute bottom-0 right-0 w-6 h-6 cursor-se-resize no-drag hover:bg-white/10 rounded-tl transition-colors"
              onMouseDown={handleResizeMouseDown}
              onTouchStart={handleResizeTouchStart}
              data-hint={t('embeddedCameraViewer.dragToResize')}
            >
              <svg
                className="w-6 h-6 text-bambu-gray/70 hover:text-bambu-gray"
                viewBox="0 0 24 24"
                fill="currentColor"
              >
                <path d="M22 22H20V20H22V22ZM22 18H20V16H22V18ZM18 22H16V20H18V22ZM22 14H20V12H22V14ZM18 18H16V16H18V18ZM14 22H12V20H14V22ZM22 10H20V8H22V10ZM18 14H16V12H18V14ZM14 18H12V16H14V18ZM10 22H8V20H10V22Z" />
              </svg>
            </div>
          )}
        </div>
      )}
      {/* Skip Objects Modal — a printer's parts, so a camera has none. */}
      {isPrinter && (
        <SkipObjectsModal
          printerId={printerId}
          isOpen={showSkipObjectsModal}
          onClose={() => setShowSkipObjectsModal(false)}
        />
      )}
      {/* Camera diagnostic modal — opens from the always-visible
          stethoscope icon AND the error-state Diagnose button (#1395
          follow-up). */}
      {showDiagnoseModal && isPrinter && (
        <CameraDiagnoseModal
          printerId={printerId}
          printerName={printer?.name || null}
          onClose={() => setShowDiagnoseModal(false)}
        />
      )}
    </div>
  );
}
