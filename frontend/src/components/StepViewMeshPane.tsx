import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Box, Loader2 } from 'lucide-react';

import { api, type ViewMeshState } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useStepThumbnailJobs, type ExpiryReason } from '../hooks/useStepThumbnailJobs';
import { VIEW_MESH_MAX_TRIANGLES } from '../utils/boundedStl';
import { stepRefusalCode, thumbnailReasonKey } from '../utils/stepThumbnailReasons';
import { Button } from './Button';
import { ModelViewer } from './ModelViewer';

/**
 * The 3D tab of a STEP file (spec step-3d-viewer-mesh §8).
 *
 * It shows the view mesh the server made of the file — a bounded binary STL from `/view-mesh` — and never the
 * original STEP. A mesh that is not ready is explained; "Prepare 3D" is offered for a missing or stale one only to
 * whoever may run the job (`library:update_all`). The job is followed by the receipt tracker; every way it ends
 * has its own sentence and reads the file's state again — a succeeded receipt alone does not mean `ready`.
 */

export type StepViewMeshPaneState = ViewMeshState | 'probe_failed';
type PaneState = StepViewMeshPaneState | 'failed';

interface StepViewMeshPaneProps {
  fileId: number;
  /** What the modal's capabilities probe said, or `probe_failed` when it could not ask. */
  initialState: StepViewMeshPaneState;
  buildVolume?: { x: number; y: number; z: number };
  theme?: 'light' | 'dark';
  exportFilename?: string;
  className?: string;
  /** The tracker's poll interval and bound — tests shorten them. */
  jobOptions?: { pollMs?: number; maxMs?: number };
  /** A preparation this pane followed ended — the file may have a new picture: the page refreshes it. */
  onPrepared?: (fileId: number) => void;
}

const EXPLANATION: Record<Exclude<PaneState, 'ready'>, string> = {
  missing: 'modelViewer.stepMesh.missing',
  stale: 'modelViewer.stepMesh.stale',
  too_large: 'modelViewer.stepMesh.tooLarge',
  source_unverified: 'modelViewer.stepMesh.sourceUnverified',
  probe_failed: 'modelViewer.stepMesh.probeFailed',
  failed: 'modelViewer.stepMesh.failedToLoad',
};

const SERVER_STATES: ReadonlySet<string> = new Set(['missing', 'stale', 'too_large', 'source_unverified']);
const EXPIRY_NOTICE: Record<ExpiryReason, string> = {
  gone: 'modelViewer.stepMesh.prepareGone',
  missing: 'modelViewer.stepMesh.prepareGone',
  timed_out: 'modelViewer.stepMesh.prepareTimedOut',
};

/** One pane per file and probe answer: a new file starts clean, and nothing of the previous one reaches it. */
export function StepViewMeshPane(props: StepViewMeshPaneProps) {
  return <FilePane key={`${props.fileId}:${props.initialState}`} {...props} />;
}

function FilePane({
  fileId,
  initialState,
  buildVolume,
  theme,
  exportFilename,
  className = '',
  jobOptions,
  onPrepared,
}: StepViewMeshPaneProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const [state, setState] = useState<PaneState>(initialState);
  const [notice, setNotice] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const alive = useRef(true);
  const onPreparedRef = useRef(onPrepared);
  onPreparedRef.current = onPrepared;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const reread = useCallback(async () => {
    try {
      const capabilities = await api.getLibraryFileCapabilities(fileId);
      if (alive.current) setState(capabilities.view_mesh ?? 'probe_failed');
    } catch {
      if (alive.current) setState('probe_failed');
    }
  }, [fileId]);

  const callbacks = useMemo(
    () => ({
      onSucceeded: (id: number) => {
        if (id !== fileId || !alive.current) return;
        setNotice(null);
        onPreparedRef.current?.(id);
        void reread();
      },
      onFailed: (id: number, code: string | null) => {
        if (id !== fileId || !alive.current) return;
        setNotice(
          code === 'canceled'
            ? t('modelViewer.stepMesh.prepareCanceled')
            : t('modelViewer.stepMesh.prepareFailed', { reason: t(thumbnailReasonKey(code)) }),
        );
        void reread();
      },
      onExpired: (id: number, reason: ExpiryReason) => {
        if (id !== fileId || !alive.current) return;
        setNotice(t(EXPIRY_NOTICE[reason]));
        onPreparedRef.current?.(id); // the job may have finished meanwhile, as the page assumes
        void reread();
      },
    }),
    [fileId, reread, t],
  );
  const jobs = useStepThumbnailJobs(callbacks, jobOptions);
  const { track } = jobs;
  const preparing = starting || jobs.activeFileIds.has(fileId);

  const prepare = useCallback(async () => {
    setNotice(null);
    setStarting(true);
    try {
      const answer = await api.createThumbnailJobs({ file_ids: [fileId] });
      if (!alive.current) return;
      const item = answer.results.find((result) => result.file_id === fileId);
      if (!item) {
        setNotice(t('modelViewer.stepMesh.prepareEmpty'));
        void reread(); // the file may have changed or left meanwhile
      } else if (!item.receipt_id) {
        setNotice(t('modelViewer.stepMesh.prepareNotQueued', { reason: t(thumbnailReasonKey(item.error_code)) }));
        void reread();
      } else {
        track(answer.jobs_epoch, [item]);
      }
    } catch (error) {
      if (alive.current) {
        setNotice(
          t('modelViewer.stepMesh.prepareNotQueued', { reason: t(thumbnailReasonKey(stepRefusalCode(error))) }),
        );
        void reread();
      }
    } finally {
      if (alive.current) setStarting(false);
    }
  }, [fileId, reread, t, track]);

  const onLoadFailure = useCallback((failure: { status: number; code: string | null }) => {
    if (!alive.current) return;
    // the GET answers a state the probe did not see (the file left the disk, the bytes changed): show that state
    if (failure.status === 404 && failure.code && SERVER_STATES.has(failure.code)) {
      setState(failure.code as ViewMeshState);
    } else {
      setState('failed');
    }
  }, []);

  if (state === 'ready') {
    return (
      <div className={`relative ${className}`}>
        <ModelViewer
          url={api.getLibraryFileViewMeshUrl(fileId)}
          fileType="stl"
          maxTriangles={VIEW_MESH_MAX_TRIANGLES}
          onLoadFailure={onLoadFailure}
          buildVolume={buildVolume}
          theme={theme}
          exportFilename={exportFilename}
          className="w-full h-full"
        />
        <div className="pointer-events-none absolute top-3 left-3 flex max-w-md flex-col gap-1">
          <span className="rounded bg-bambu-dark/70 px-2 py-1 text-xs text-bambu-gray">
            {t('modelViewer.stepMesh.caption')}
          </span>
          {/* how the preparation ended stays said even when another job made the mesh ready meanwhile */}
          {notice && (
            <span role="status" className="rounded bg-bambu-dark/70 px-2 py-1 text-xs text-white">
              {notice}
            </span>
          )}
        </div>
      </div>
    );
  }

  const canPrepare = (state === 'missing' || state === 'stale') && hasPermission('library:update_all');
  return (
    <div className={`flex flex-col items-center justify-center gap-3 p-6 text-center ${className}`}>
      <Box className="w-10 h-10 text-bambu-gray" aria-hidden="true" />
      {notice && (
        <p role="status" className="max-w-md text-sm text-white">
          {notice}
        </p>
      )}
      <p className="max-w-md text-sm text-bambu-gray">{t(EXPLANATION[state])}</p>
      {preparing ? (
        <p className="flex items-center gap-2 text-sm text-bambu-gray">
          <Loader2 className="w-4 h-4 animate-spin" aria-hidden="true" />
          {t('modelViewer.stepMesh.preparing')}
        </p>
      ) : (
        canPrepare && (
          <Button size="sm" onClick={() => void prepare()}>
            {t('modelViewer.stepMesh.prepare')}
          </Button>
        )
      )}
    </div>
  );
}
