import { useRef, useState, type DragEvent } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { isPrintable } from '../../lib/fileTags';
import { dropRejectionKey, partitionDroppedFiles } from '../../utils/printableDrop';
import type { SequencedFile } from '../QueueSequencer';

/**
 * Files dropped on a queue section: the same door as the old queue card and the AutoQueue panel.
 * Every file goes to the library (deduplicated), is answered for, and the printable ones with a
 * recorded model go on to the Schedule dialog. `refuse` adds the target's own check (a printer's
 * model); it returns a toast already said, or nothing to accept the file.
 */
export function useFileDrop({ enabled, refuse, onQueued }: {
  enabled: boolean;
  refuse?: (slicedFor: string, fileName: string) => string | null;
  onQueued: (files: SequencedFile[]) => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const counter = useRef(0);
  const carriesFiles = (e: DragEvent<HTMLElement>) => enabled && e.dataTransfer.types.includes('Files');

  const handlers = {
    onDragEnter: (e: DragEvent<HTMLElement>) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      counter.current += 1;
      if (counter.current === 1) setDragging(true);
    },
    onDragOver: (e: DragEvent<HTMLElement>) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    },
    onDragLeave: (e: DragEvent<HTMLElement>) => {
      if (!enabled) return;
      e.preventDefault();
      counter.current = Math.max(0, counter.current - 1);
      if (counter.current === 0) setDragging(false);
    },
    onDrop: async (e: DragEvent<HTMLElement>) => {
      if (!carriesFiles(e)) return;
      e.preventDefault();
      counter.current = 0;
      setDragging(false);
      const { candidates, rejected } = partitionDroppedFiles(Array.from(e.dataTransfer.files));
      for (const { file, rejection } of rejected) showToast(t(dropRejectionKey(rejection), { filename: file.name }), 'error');
      if (candidates.length === 0) return;
      setUploading(true);
      try {
        const queued: SequencedFile[] = [];
        for (const candidate of candidates) {
          try {
            const result = await api.uploadLibraryFile(candidate, null);
            const created = result.outcome === 'created';
            if (!created) showToast(t('fileManager.dedupUsedExisting', { name: result.filename }), 'info');
            const drop = async (message: string) => {
              if (created) await api.deleteLibraryFile(result.id).catch(() => {});
              showToast(message, 'error');
            };
            if (!isPrintable(result)) {
              await drop(t('printers.dropNoGcodeInside', { filename: candidate.name }));
              continue;
            }
            // No recorded model: nothing can be verified, so the file is refused rather than queued on a guess.
            const slicedFor = (result.metadata as Record<string, unknown>)?.sliced_for_model as string | undefined;
            if (!slicedFor) {
              await drop(t('printers.dropNoSlicedForModel', { filename: candidate.name }));
              continue;
            }
            const refusal = refuse?.(slicedFor, candidate.name);
            if (refusal) {
              await drop(refusal);
              continue;
            }
            queued.push({ id: result.id, name: result.filename });
          } catch (err) {
            // The server's own sentence when it answered (a 503 says what to do); the generic line otherwise.
            showToast(err instanceof ApiError ? err.message : t('common.uploadFailed'), 'error');
          }
        }
        void queryClient.invalidateQueries({ queryKey: ['library-files'] });
        void queryClient.invalidateQueries({ queryKey: ['library-stats'] });
        if (queued.length > 0) onQueued(queued);
      } finally {
        setUploading(false);
      }
    },
  };

  return { handlers, dragging, uploading };
}
