/**
 * Background slice-job tracker (Phase 2 of 0.5.x slicer cycle).
 *
 * SliceModal calls `trackJob(id, kind, sourceName)` after enqueuing and
 * closes immediately. This context keeps the job-id list, polls each one,
 * and shows toasts on terminal state. Lives at app level so polling
 * continues across navigation — slicing can run in the background while
 * the user does other things.
 *
 * Each tracked job also gets a persistent toast (`slice-job-{id}`) with a
 * spinner + elapsed-time counter that updates every second so the user has
 * a continuous visual indicator while a long slice is running. The toast
 * is replaced by a transient success/error toast on terminal state.
 */
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';
import {
  api,
  type AssemblyJobResult,
  type SliceJobProgress,
  type SliceJobState,
  type SliceJobStatus,
} from '../api/client';
import { notJoined } from '../utils/assemblyResult';
import { invalidateMadeFiles } from '../utils/queryInvalidation';
import { useToast } from './ToastContext';
import { useAuth } from './AuthContext';
import { AlertModal } from '../components/AlertModal';
import { PrintModal } from '../components/PrintModal';

/** `assembly`: an "Assemble project" job, handed over when its dialog is closed while it still runs. */
export type TrackedJobKind = 'libraryFile' | 'archive' | 'assembly';

interface TrackedJob {
  id: number;
  kind: TrackedJobKind;
  sourceName: string;
}

interface SliceJobTrackerContextValue {
  trackJob: (id: number, kind: TrackedJobKind, sourceName: string) => void;
  activeJobs: TrackedJob[];
}

const SliceJobTrackerContext = createContext<SliceJobTrackerContextValue | null>(null);

const POLL_INTERVAL_MS = 1500;
const TICK_INTERVAL_MS = 1000;

const toastIdFor = (jobId: number) => `slice-job-${jobId}`;

// The "Sliced X" toast carries an "Add to queue" action (#3880), so it stays up long enough to be clicked.
const COMPLETED_TOAST_MS = 10_000;

/** What the "Add to queue" action opens: the file the slice produced, in the queue's print dialog. */
interface PrintTarget {
  libraryFileId?: number;
  archiveId?: number;
  name: string;
}

/** Decode percent-encoded characters in a filename so the toast doesn't
 * show `stormtrooper-helmet%20h2d.3mf` for files that came from a source
 * with URL-encoded names. Wrapped in try/catch because malformed encodings
 * (`%XY` where XY isn't hex) throw URIError. */
function prettifyFilename(name: string): string {
  try {
    return decodeURIComponent(name);
  } catch {
    return name;
  }
}

function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const remS = s % 60;
  if (m < 60) return `${m}m ${remS}s`;
  const h = Math.floor(m / 60);
  const remM = m % 60;
  return `${h}h ${remM}m`;
}

export function SliceJobTrackerProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const { showToast, showPersistentToast, dismissToast } = useToast();
  const { hasPermission } = useAuth();
  // Read through a ref so completeJob (a dependency of the poll loop) keeps its identity, and the poller is not
  // restarted, whenever the auth context hands out a new hasPermission.
  const hasPermissionRef = useRef(hasPermission);
  hasPermissionRef.current = hasPermission;
  const queryClient = useQueryClient();
  // The sliced files the user chose to queue from the toasts, in the order chosen: the print dialog opens on the
  // first, and the next one opens when it closes -- a later toast's action never replaces a dialog being answered.
  // Each choice gets its own number, the dialog's key: the same file chosen twice is two dialogs, never one
  // instance carrying the first one's state into the second.
  const [printTargets, setPrintTargets] = useState<(PrintTarget & { choice: number })[]>([]);
  const choices = useRef(0);
  const printTarget = printTargets[0] ?? null;
  const [activeJobs, setActiveJobs] = useState<TrackedJob[]>([]);
  // A failed slice surfaces as an acknowledge-only modal (see the failed
  // branch below) rather than an auto-dismissing toast.
  const [sliceError, setSliceError] = useState<{ title?: string; name: string; detail: string } | null>(null);

  // Stable mutable ref so the polling effect can read the current list
  // without re-subscribing every time it changes.
  const activeJobsRef = useRef<TrackedJob[]>([]);
  activeJobsRef.current = activeJobs;

  // Per-job start time, latest phase, and latest progress snapshot, kept
  // in refs so the 1s tick doesn't need to re-render on every update.
  const startedAtRef = useRef<Map<number, number>>(new Map());
  const phaseRef = useRef<Map<number, SliceJobStatus>>(new Map());
  const progressRef = useRef<Map<number, SliceJobProgress | null>>(new Map());

  // Job ids whose terminal state has already been handled. `completeJob` shows
  // a toast and invalidates two query keys, so it has to run exactly once per
  // job however many callers reach it — see the poll loop below for how more
  // than one used to.
  const finishedRef = useRef<Set<number>>(new Set());

  const renderProgressToast = useCallback(
    (job: TrackedJob) => {
      const startedAt = startedAtRef.current.get(job.id);
      if (startedAt == null) return;
      const elapsedSecs = (Date.now() - startedAt) / 1000;
      const phase = phaseRef.current.get(job.id) ?? 'pending';
      const elapsedStr = formatElapsed(elapsedSecs);
      const progress = progressRef.current.get(job.id) ?? null;
      if (job.kind === 'assembly') {
        showPersistentToast(
          toastIdFor(job.id),
          t('fileManager.assemble.toast.running', { name: job.sourceName, elapsed: elapsedStr }),
          'loading',
        );
        return;
      }
      // When the sidecar has emitted at least one progress frame, weave
      // the stage label + percent into the toast — that's what makes the
      // wait feel professional ("Generating G-code 75%" beats "Slicing X
      // — 47s"). Falls back to the elapsed-time-only message when there's
      // no progress yet (queued/Initializing) or sidecar is older without
      // --pipe support.
      const hasUseful = progress && progress.stage && progress.total_percent > 0;
      if (phase === 'running' && hasUseful && (progress.multi_plate_count ?? 0) > 1 && progress.multi_plate_index) {
        // Sliced one after another: each plate's progress runs from nothing to the end again.
        showPersistentToast(
          toastIdFor(job.id),
          t('slice.runningWithProgressPlate', {
            plate: progress.multi_plate_index,
            total: progress.multi_plate_count,
            name: prettifyFilename(job.sourceName),
            stage: progress.stage,
            percent: Math.min(100, Math.max(0, Math.round(progress.total_percent))),
            elapsed: elapsedStr,
          }),
          'loading',
        );
        return;
      }
      if (phase === 'running' && hasUseful) {
        showPersistentToast(
          toastIdFor(job.id),
          t('slice.runningWithProgress', '{{name}} – {{stage}} ({{percent}}%) – {{elapsed}}', {
            name: prettifyFilename(job.sourceName),
            stage: progress.stage,
            percent: Math.min(100, Math.max(0, Math.round(progress.total_percent))),
            elapsed: elapsedStr,
          }),
          'loading',
        );
        return;
      }
      const messageKey = phase === 'pending' ? 'slice.queuedToast' : 'slice.runningToast';
      const fallback =
        phase === 'pending'
          ? 'Queued: {{name}} – {{elapsed}}'
          : 'Slicing {{name}} – {{elapsed}}';
      showPersistentToast(
        toastIdFor(job.id),
        t(messageKey, fallback, { name: prettifyFilename(job.sourceName), elapsed: elapsedStr }),
        'loading',
      );
    },
    [showPersistentToast, t],
  );

  const trackJob = useCallback(
    (id: number, kind: TrackedJobKind, sourceName: string) => {
      setActiveJobs((prev) => (prev.some((j) => j.id === id) ? prev : [...prev, { id, kind, sourceName }]));
      startedAtRef.current.set(id, Date.now());
      phaseRef.current.set(id, 'pending');
      progressRef.current.set(id, null);
      // Re-tracking an id re-arms it. Ids come from a database sequence so this
      // cannot collide in practice; clearing here is what keeps the set from
      // becoming a permanent record of every job the session ever saw.
      finishedRef.current.delete(id);
      // Render the initial frame immediately so the user sees the toast
      // before the first tick lands (~1s delay otherwise).
      renderProgressToast({ id, kind, sourceName });
    },
    [renderProgressToast],
  );

  const completeJob = useCallback(
    (job: TrackedJob, state: SliceJobState) => {
      // Guard, not an optimisation: everything below is a side effect the user
      // sees, and a second call would repeat all of it. Filtering activeJobs is
      // a state update, so `activeJobsRef.current` still names this job for
      // every poll round that resolved in the same batch.
      if (finishedRef.current.has(job.id)) return;
      finishedRef.current.add(job.id);

      setActiveJobs((prev) => prev.filter((j) => j.id !== job.id));
      startedAtRef.current.delete(job.id);
      phaseRef.current.delete(job.id);
      progressRef.current.delete(job.id);

      // Replace the persistent progress toast with a transient
      // success/error toast (auto-dismisses, same as showToast).
      dismissToast(toastIdFor(job.id));

      if (job.kind === 'assembly') {
        // An assembly job always completes with its own verdict; "failed" here is a stop or a bug.
        const result = state.result as unknown as AssemblyJobResult | undefined;
        const missed = result?.printers.filter((row) => row.status !== 'ok') ?? [];
        // An order's project that did not join its product: the order still waits for a plate, so it is no plain success.
        const outside = notJoined(result);
        const whole = missed.length === 0 && (result?.kept.length ?? 0) === 0;
        const clean = whole && outside.length === 0;
        if (state.status === 'completed' && result?.outcome === 'ok' && clean) {
          showToast(t('fileManager.assemble.toast.done', { name: job.sourceName }), 'success');
        } else if (state.status === 'completed' && result?.outcome === 'ok') {
          // Saved for some printers only, or the previous files stayed. The dialog that would have shown the
          // summary is closed, so this is acknowledged — never a green toast over a missing project.
          const lines = missed.map(
            (row) =>
              `${row.model ? `${row.model} – ${row.label}` : row.label}: ${t(
                `fileManager.assemble.reason.${row.reason}`,
                { defaultValue: t('fileManager.assemble.reason.unknown', { reason: row.reason }), ...row.reason_args },
              )}`,
          );
          if (result.kept.length > 0) lines.push(t('fileManager.assemble.kept', { count: result.kept.length }));
          lines.push(...outside.map((said) => t(`prepare.notJoined.${said}`)));
          setSliceError({
            title: t(whole ? 'prepare.notJoined.title' : 'fileManager.assemble.partialTitle'),
            name: job.sourceName,
            detail: lines.join('\n'),
          });
        } else if (state.status === 'failed' && state.error_status === 499) {
          showToast(t('fileManager.assemble.toast.stopped', { name: job.sourceName }), 'warning');
        } else {
          const reason = result?.reason ?? '';
          setSliceError({
            title: t('fileManager.assemble.failedTitle'),
            name: job.sourceName,
            detail:
              state.status === 'completed'
                ? t(`fileManager.assemble.reason.${reason}`, {
                    defaultValue: t('fileManager.assemble.reason.unknown', { reason }),
                  })
                : state.error_detail || t('fileManager.assemble.failed'),
          });
        }
        invalidateMadeFiles(queryClient);
        return;
      }

      if (state.status === 'completed') {
        // ⚠️ A slice whose source lives on an external mount but could not be
        // written there lands in managed storage instead. It succeeded, so the
        // success toast is honest — but saying only that is what made the
        // original bug invisible: the file appeared in the right folder in the
        // UI and never reached the share the user was looking at.
        const fallback =
          state.result && 'external_write_fallback' in state.result
            ? state.result.external_write_fallback
            : null;
        // "Add to queue" (#3880) opens the queue's print dialog for the file the slice produced: a library file,
        // or an archive when an archive was re-sliced. Only for someone who may queue prints; queueing an archive
        // also takes a reprint right (the Archives page's Schedule), and a re-sliced archive is its slicer's, so
        // either reprint right covers it.
        const result = state.result;
        // One file per plate (upstream #2818): the toast names the source, so it says how many files there are, and
        // offers none of them to the queue – the result's own id is only the first plate's.
        const files =
          (result && ('library_file_ids' in result ? result.library_file_ids : 'archive_ids' in result ? result.archive_ids : null))
            ?.length ?? 1;
        const can = hasPermissionRef.current;
        const target: PrintTarget | null =
          !result || files > 1 || !can('queue:create')
            ? null
            : job.kind === 'archive'
              ? 'archive_id' in result && result.archive_id && (can('archives:reprint_own') || can('archives:reprint_all'))
                ? { archiveId: result.archive_id, name: result.name }
                : null
              : 'library_file_id' in result && result.library_file_id
                ? { libraryFileId: result.library_file_id, name: result.name }
                : null;
        const options = target
          ? {
              action: {
                label: t('slice.addToQueue'),
                onClick: () => {
                  const choice = ++choices.current;
                  setPrintTargets((queued) => [...queued, { ...target, choice }]);
                },
              },
              durationMs: COMPLETED_TOAST_MS,
            }
          : undefined;
        const name = prettifyFilename(job.sourceName);
        const said = fallback
          ? t('slice.externalFallbackToast', { name, reason: fallback })
          : files > 1
            ? t('slice.completedFilesToast', { name, count: files })
            : t('slice.completedToast', 'Sliced {{name}}', { name });
        const sliceOutside = result != null && 'not_joined' in result && result.not_joined === true;
        showToast(
          sliceOutside ? `${said.replace(/\.$/, '')}. ${t('slice.notJoinedToast')}` : said,
          fallback || sliceOutside ? 'warning' : 'success',
          options,
        );
      } else if (state.status === 'failed') {
        // A failed slice surfaces as an acknowledge-only modal, not a toast:
        // the slicer's reason (e.g. "objects over the bed boundary") is
        // actionable and a 3s toast hides it before it can be read.
        setSliceError({
          name: prettifyFilename(job.sourceName),
          detail: state.error_detail || t('slice.failed', 'Slice failed'),
        });
      }

      // Refresh whichever list owns the result, and the orders and products it may be a plate of now.
      invalidateMadeFiles(queryClient);
      queryClient.invalidateQueries({ queryKey: ['archives'] });
    },
    [dismissToast, queryClient, showToast, t],
  );

  // Status polling. Updates phase on each successful poll and triggers
  // completeJob on terminal states.
  useEffect(() => {
    if (activeJobs.length === 0) return;
    let cancelled = false;
    // setInterval does not await an async callback, so a tick fires whether or
    // not the previous one came back. Slicing a large project blocks the
    // backend for seconds at a time, and every tick that piled up during the
    // stall had already captured a snapshot naming the job as active. They all
    // resolved `completed` together and each called completeJob — which is how
    // one slice produced a stream of "Sliced X" toasts. Letting only one round
    // be in flight fixes that at the source, and stops queueing requests
    // against a backend that is already saturated.
    let polling = false;
    const interval = setInterval(async () => {
      if (cancelled || polling) return;
      polling = true;
      try {
        const snapshot = [...activeJobsRef.current];
        for (const job of snapshot) {
          try {
            const state = await api.getSliceJob(job.id);
            // The tracker may have been torn down while this was in flight.
            if (cancelled) return;
            phaseRef.current.set(job.id, state.status);
            // Capture the latest progress snapshot if the sidecar fed one
            // through. The 1s tick re-renders the toast off this ref.
            if (state.progress) {
              progressRef.current.set(job.id, state.progress);
            }
            if (state.status === 'completed' || state.status === 'failed') {
              completeJob(job, state);
            }
          } catch {
            // Transient poll failure — stay tracked, retry next tick.
          }
        }
      } finally {
        polling = false;
      }
    }, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [activeJobs.length, completeJob]);

  // 1Hz tick that re-renders each persistent progress toast with the
  // current elapsed time. Independent of the status poll so the counter
  // stays smooth even while the backend is slow to respond.
  useEffect(() => {
    if (activeJobs.length === 0) return;
    const tick = setInterval(() => {
      for (const job of activeJobsRef.current) {
        renderProgressToast(job);
      }
    }, TICK_INTERVAL_MS);
    return () => clearInterval(tick);
  }, [activeJobs.length, renderProgressToast]);

  return (
    <SliceJobTrackerContext.Provider value={{ trackJob, activeJobs }}>
      {children}
      {printTarget && (
        <PrintModal
          key={printTarget.choice}
          mode="add-to-queue"
          libraryFileId={printTarget.libraryFileId}
          archiveId={printTarget.archiveId}
          archiveName={prettifyFilename(printTarget.name)}
          // Both fire on a submit: dropping this very target is what makes the second a no-op.
          onClose={() => setPrintTargets((queued) => queued.filter((each) => each !== printTarget))}
          onSuccess={() => setPrintTargets((queued) => queued.filter((each) => each !== printTarget))}
        />
      )}
      {sliceError && (
        <AlertModal
          title={sliceError.title ?? t('slice.failedTitle', 'Slice failed')}
          subtitle={sliceError.name}
          message={sliceError.detail}
          onClose={() => setSliceError(null)}
        />
      )}
    </SliceJobTrackerContext.Provider>
  );
}

export function useSliceJobTracker(): SliceJobTrackerContextValue {
  const ctx = useContext(SliceJobTrackerContext);
  if (!ctx) {
    throw new Error('useSliceJobTracker must be used inside SliceJobTrackerProvider');
  }
  return ctx;
}
