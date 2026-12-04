import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { Link } from 'react-router';
import { api, ApiError } from '../../api/client';
import type { VersionComparison } from '../../api/client';
import { useToast } from '../../contexts/ToastContext';
import { Button } from '../Button';
import { Modal } from '../Modal';
import { VersionPairingStep } from './VersionPairingStep';

type Note = 'same' | 'duplicate' | 'source_changed' | null;

/**
 * «Upload a new version» / «Return the previous version» from a file's card or menu (spec
 * library-file-new-version r3, §1–§2). The bytes — a chosen file, or the version kept before the last one — are
 * staged on the server, the plates and renamed parts are paired in ``VersionPairingStep``, the version is written.
 * Same bytes and bytes another file already holds are explained, never written; a file that changed while the
 * operator was pairing is staged again. Closes only by its buttons or Esc (``Modal``).
 */
export function NewVersionDialog({
  fileId,
  fileName,
  mode,
  onClose,
}: {
  fileId: number;
  fileName: string;
  mode: 'upload' | 'previous';
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const [comparison, setComparison] = useState<VersionComparison | null>(null);
  const [note, setNote] = useState<Note>(null);
  const [duplicateOf, setDuplicateOf] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const chosen = useRef<File | null>(null);
  const started = useRef(false);

  const stage = async () => {
    setBusy(true);
    setNote(null);
    setComparison(null);
    try {
      const staged =
        mode === 'previous'
          ? await api.stagePreviousLibraryVersion(fileId)
          : chosen.current
            ? await api.stageLibraryVersion(fileId, chosen.current)
            : null;
      if (!staged) return;
      if (staged.same_bytes) {
        setNote('same');
        showToast(t('fileManager.version.sameVersion'), 'info');
      } else if (staged.duplicate_of !== null) {
        setDuplicateOf(staged.duplicate_of);
        setNote('duplicate');
      } else {
        setComparison(staged);
      }
    } catch (err) {
      showToast(err instanceof Error ? err.message : t('fileManager.uploadFailed'), 'error');
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    // «Return the previous version» has nothing to choose: its bytes are staged at once.
    if (mode === 'previous' && !started.current) {
      started.current = true;
      void stage();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode]);

  const commit = async (platePairs: Record<number, number | null>, acceptedRenames: Array<[string, string]>) => {
    if (!comparison) return;
    setBusy(true);
    try {
      const written = await api.commitLibraryVersion(fileId, {
        stage_id: comparison.stage_id,
        identity: comparison.identity,
        plate_pairs: platePairs,
        accepted_renames: acceptedRenames,
      });
      showToast(
        written.outcome === 'same_bytes'
          ? t('fileManager.version.sameVersion')
          : t('fileManager.version.written', { name: written.filename }),
        'success',
      );
      for (const key of [['library-file'], ['library-files'], ['library-version'], ['products'], ['projects']]) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.code === 'source_changed') {
        setComparison(null);
        setNote('source_changed');
      } else {
        showToast(err instanceof Error ? err.message : t('fileManager.uploadFailed'), 'error');
      }
    } finally {
      setBusy(false);
    }
  };

  const title =
    mode === 'previous'
      ? t('versionMigration.actions.previousTitle', { name: fileName })
      : t('versionMigration.actions.uploadTitle', { name: fileName });

  return (
    <Modal
      onClose={onClose}
      closeDisabled={busy}
      title={title}
      size="lg"
      footer={
        <div className="flex justify-end">
          <Button variant="secondary" onClick={onClose} disabled={busy}>
            {t('common.close')}
          </Button>
        </div>
      }
    >
      <div className="p-4 space-y-3 text-sm">
        {mode === 'upload' && (
          <div>
            <label htmlFor="new-version-file" className="block text-xs text-bambu-gray mb-1">
              {t('versionMigration.actions.chooseFile')}
            </label>
            <input
              id="new-version-file"
              type="file"
              accept=".3mf,.gcode"
              disabled={busy}
              onChange={(e) => {
                chosen.current = e.target.files?.[0] ?? null;
                if (chosen.current) void stage();
              }}
              className="text-white"
            />
          </div>
        )}

        {busy && !comparison && <Loader2 className="w-5 h-5 animate-spin text-bambu-gray" />}

        {note === 'same' && <p className="text-blue-700 dark:text-blue-400">{t('fileManager.version.sameVersion')}</p>}
        {note === 'duplicate' && duplicateOf !== null && (
          <div className="text-amber-700 dark:text-amber-400 space-y-1">
            <p>{t('fileManager.version.duplicateOf')}</p>
            <Link to={`/files?selected=${duplicateOf}`} onClick={onClose} className="underline">
              {t('fileManager.version.openDuplicate')}
            </Link>
            <p>{t('fileManager.version.duplicateHint')}</p>
          </div>
        )}
        {note === 'source_changed' && (
          <div className="text-amber-700 dark:text-amber-400 flex items-center gap-2">
            <span>{t('fileManager.version.sourceChanged')}</span>
            <button type="button" className="underline" onClick={() => void stage()}>
              {t('fileManager.version.reviewAgain')}
            </button>
          </div>
        )}

        {comparison && <VersionPairingStep comparison={comparison} onDecide={commit} busy={busy} />}
      </div>
    </Modal>
  );
}
