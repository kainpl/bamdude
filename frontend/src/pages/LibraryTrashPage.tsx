import { useEffect, useMemo, useState } from 'react';
import { NumberInput } from '../components/NumberInput';
import { Link, useNavigate } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, ImageOff, RotateCcw, Save, Trash2, Loader2 } from 'lucide-react';

import { api } from '../api/client';
import type { TrashRestoreConflict } from '../api/client';
import { RestoreDuplicateDialog } from '../components/RestoreDuplicateDialog';
import { Button } from '../components/Button';
import { ConfirmModal } from '../components/ConfirmModal';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { invalidateProductFiles } from '../utils/queryInvalidation';
import { formatFileSize } from '../utils/file';
import { parseUTCDate } from '../utils/date';
import { QueuedImg } from '../components/QueuedImg';

function formatRelativeDays(iso: string, t: (key: string, opts?: Record<string, unknown>) => string): string {
  const target = parseUTCDate(iso);
  if (!target) return '';
  const days = Math.ceil((target.getTime() - Date.now()) / (1000 * 60 * 60 * 24));
  if (days <= 0) return t('libraryTrash.anyMoment', { defaultValue: 'any moment' });
  if (days === 1) return t('libraryTrash.oneDay', { defaultValue: '1 day' });
  return t('libraryTrash.nDays', { count: days, defaultValue: `${days} days` });
}

function formatDeletedAt(iso: string): string {
  const date = parseUTCDate(iso);
  return date ? date.toLocaleString() : iso;
}

type PendingAction =
  | { type: 'delete'; id: number; filename: string }
  | { type: 'empty' }
  | { type: 'bulkDelete'; count: number }
  | null;

export function LibraryTrashPage() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission } = useAuth();
  const [pending, setPending] = useState<PendingAction>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  // Restoring is the one remaining way byte-identical duplicates can come back,
  // so every restore is checked first and asked about once, with the list.
  const [restoreConflicts, setRestoreConflicts] = useState<{
    ids: number[];
    conflicts: TrashRestoreConflict[];
  } | null>(null);
  const [checkingRestore, setCheckingRestore] = useState(false);

  const isAdmin = hasPermission('library:purge');

  const trashQuery = useQuery({
    queryKey: ['library-trash'],
    queryFn: () => api.listLibraryTrash(200, 0),
  });

  const settingsQuery = useQuery({
    queryKey: ['library-trash-settings'],
    queryFn: () => api.getLibraryTrashSettings(),
    enabled: isAdmin,
  });

  const [retentionDraft, setRetentionDraft] = useState<number | null>(null);
  useEffect(() => {
    if (settingsQuery.data && retentionDraft === null) {
      setRetentionDraft(settingsQuery.data.retention_days);
    }
  }, [settingsQuery.data, retentionDraft]);

  const updateRetentionMutation = useMutation({
    mutationFn: (days: number) => {
      // Preserve current auto-purge config — this control only touches retention.
      const current = settingsQuery.data;
      return api.updateLibraryTrashSettings({
        retention_days: days,
        auto_purge_enabled: current?.auto_purge_enabled ?? false,
        auto_purge_days: current?.auto_purge_days ?? 90,
        auto_purge_include_never_printed: current?.auto_purge_include_never_printed ?? true,
      });
    },
    onSuccess: (res) => {
      showToast(t('libraryTrash.toast.retentionSaved', { days: res.retention_days }), 'success');
      queryClient.invalidateQueries({ queryKey: ['library-trash-settings'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
    },
    onError: (e: Error) => showToast(e.message || t('libraryTrash.toast.retentionFailed'), 'error'),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => api.hardDeleteLibraryTrash(id),
    onSuccess: () => {
      showToast(t('libraryTrash.toast.purged'), 'success');
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
    },
    onError: (e: Error) => {
      // Backend returns 409 with structured detail when an active archive
      // pins the file. Surface the count so the user knows what to do.
      const msg = e.message || '';
      const pinnedMatch = msg.match(/(\d+)\s+active archive/i);
      if (pinnedMatch) {
        showToast(t('libraryTrash.toast.pinnedByArchives', { count: parseInt(pinnedMatch[1], 10) }), 'error');
      } else {
        showToast(t('libraryTrash.toast.purgeFailed', { message: msg }), 'error');
      }
    },
  });

  const emptyMutation = useMutation({
    mutationFn: () => api.emptyLibraryTrash(),
    onSuccess: (result) => {
      if (result.skipped_pinned > 0) {
        showToast(
          t('libraryTrash.toast.emptiedSomeSkipped', {
            deleted: result.deleted,
            skipped: result.skipped_pinned,
          }),
          'success',
        );
      } else {
        showToast(t('libraryTrash.toast.emptied', { count: result.deleted }), 'success');
      }
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
    },
    onError: (e: Error) => showToast(e.message || t('libraryTrash.toast.emptyFailed'), 'error'),
  });

  // Bulk restore / delete run the per-item endpoints in parallel — backend has
  // no bulk routes and trash sizes are typically dozens, so Promise.all is fine.
  const bulkRestoreMutation = useMutation({
    // ⚠️ allSettled, not all: with the backend now refusing a restore that would
    // recreate a duplicate, Promise.all would reject on the first refusal and
    // leave the remaining requests in flight, unreported either way.
    mutationFn: (ids: number[]) =>
      Promise.allSettled(ids.map((id) => api.restoreLibraryTrash(id, true))),
    onSuccess: (results, ids) => {
      // ⚠️ allSettled never rejects, so a refusal would otherwise pass as
      // success. Count what actually landed and say so.
      const failed = results.filter((r) => r.status === 'rejected').length;
      const restored = ids.length - failed;
      if (failed > 0) {
        showToast(t('libraryTrash.toast.restoredSomeFailed', { restored, failed }), 'error');
      } else {
        showToast(
          restored === 1
            ? t('libraryTrash.toast.restored')
            : t('libraryTrash.toast.bulkRestored', { count: restored }),
          'success',
        );
      }
      setSelected(new Set());
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      // A restored file brings its plates back to its products (WS-13 E1 CL4).
      invalidateProductFiles(queryClient);
    },
    onError: (e: Error) => showToast(e.message || t('libraryTrash.toast.restoreFailed'), 'error'),
  });

  /** Ask the backend which of these would recreate a duplicate, then act. */
  const beginRestore = async (ids: number[]) => {
    setCheckingRestore(true);
    try {
      const conflicts = await api.checkLibraryTrashRestore(ids);
      if (conflicts.length === 0) {
        bulkRestoreMutation.mutate(ids);
        return;
      }
      setRestoreConflicts({ ids, conflicts });
    } catch {
      // The check is an extra courtesy, not a gate on the feature — if it fails,
      // fall through to the restore itself rather than blocking the user.
      bulkRestoreMutation.mutate(ids);
    } finally {
      setCheckingRestore(false);
    }
  };

  const bulkDeleteMutation = useMutation({
    mutationFn: (ids: number[]) => Promise.all(ids.map((id) => api.hardDeleteLibraryTrash(id))),
    onSuccess: (_, ids) => {
      showToast(t('libraryTrash.toast.bulkPurged', { count: ids.length }), 'success');
      setSelected(new Set());
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
    },
    onError: (e: Error) => showToast(e.message || t('libraryTrash.toast.purgeFailed'), 'error'),
  });

  const items = useMemo(() => trashQuery.data?.items ?? [], [trashQuery.data?.items]);
  const retentionDays = trashQuery.data?.retention_days ?? 30;
  const totalBytes = useMemo(() => items.reduce((sum, i) => sum + i.file_size, 0), [items]);
  const allSelected = items.length > 0 && items.every((i) => selected.has(i.id));
  const someSelected = selected.size > 0 && !allSelected;

  const toggleOne = (id: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleAll = () => {
    setSelected((prev) => (prev.size === items.length ? new Set() : new Set(items.map((i) => i.id))));
  };

  const handleConfirm = () => {
    if (!pending) return;
    if (pending.type === 'delete') {
      deleteMutation.mutate(pending.id);
    } else if (pending.type === 'bulkDelete') {
      bulkDeleteMutation.mutate(Array.from(selected));
    } else {
      emptyMutation.mutate();
    }
    setPending(null);
  };

  return (
    <div className="p-4 max-w-screen-2xl mx-auto">
      <div className="flex items-center gap-3 mb-4">
        <Link
          to="/files"
          className="inline-flex items-center gap-1 text-sm text-bambu-gray hover:text-white"
        >
          <ArrowLeft className="w-4 h-4" /> {t('libraryTrash.backToFiles')}
        </Link>
      </div>

      <div className="flex items-start justify-between mb-4 gap-4 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold text-white">
            {t('libraryTrash.title')}
          </h1>
          <p className="text-sm text-bambu-gray mt-1">
            {isAdmin
              ? t('libraryTrash.subtitleAdmin', { days: retentionDays })
              : t('libraryTrash.subtitleUser', { days: retentionDays })}
          </p>
        </div>
        {items.length > 0 && (
          <Button
            variant="secondary"
            onClick={() => setPending({ type: 'empty' })}
            className="text-red-700 dark:text-red-400"
          >
            <Trash2 className="w-4 h-4 mr-1" />
            {t('libraryTrash.emptyTrash')}
          </Button>
        )}
      </div>

      {isAdmin && settingsQuery.data && (
        <div className="mb-4 border border-bambu-dark-tertiary rounded-lg p-3 flex items-center gap-3 bg-bambu-dark-secondary/40">
          <label htmlFor="retention-days" className="text-sm font-medium text-white">
            {t('libraryTrash.retentionLabel')}
          </label>
          <NumberInput
            id="retention-days"
            min={1}
            max={365}
            value={retentionDraft ?? settingsQuery.data.retention_days}
            onChange={(v) => setRetentionDraft(v)}
            integer
            fallback={0}
            className="w-20 rounded border border-bambu-dark-tertiary bg-bambu-dark text-sm px-2 py-1 text-white"
          />
          <span className="text-sm text-bambu-gray">{t('libraryTrash.days')}</span>
          <Button
            variant="secondary"
            onClick={() => retentionDraft != null && updateRetentionMutation.mutate(retentionDraft)}
            disabled={
              updateRetentionMutation.isPending ||
              retentionDraft == null ||
              retentionDraft === settingsQuery.data.retention_days
            }
            className="ml-auto"
          >
            <Save className="w-4 h-4 mr-1" />
            {t('common.save')}
          </Button>
        </div>
      )}

      {trashQuery.isLoading ? (
        <div className="flex items-center gap-2 text-bambu-gray">
          <Loader2 className="w-4 h-4 animate-spin" /> {t('libraryTrash.loading')}
        </div>
      ) : items.length === 0 ? (
        <div className="border border-dashed border-bambu-dark-tertiary rounded-lg p-12 text-center">
          <p className="text-bambu-gray">{t('libraryTrash.empty')}</p>
        </div>
      ) : (
        <>
          <div className="flex items-center justify-between mb-2">
            <div className="text-xs text-bambu-gray">
              {t('libraryTrash.summary', { count: items.length, size: formatFileSize(totalBytes) })}
            </div>
            {selected.size > 0 && (
              <div className="flex items-center gap-2 text-sm">
                <span className="text-bambu-gray">
                  {t('libraryTrash.selectionCount', { count: selected.size })}
                </span>
                <Button
                  variant="secondary"
                  onClick={() => beginRestore(Array.from(selected))}
                  disabled={bulkRestoreMutation.isPending || checkingRestore}
                >
                  <RotateCcw className="w-4 h-4 mr-1" />
                  {t('libraryTrash.bulkRestore')}
                </Button>
                <Button
                  variant="secondary"
                  onClick={() => setPending({ type: 'bulkDelete', count: selected.size })}
                  disabled={bulkDeleteMutation.isPending}
                  className="text-red-700 dark:text-red-400"
                >
                  <Trash2 className="w-4 h-4 mr-1" />
                  {t('libraryTrash.bulkPurge')}
                </Button>
              </div>
            )}
          </div>
          <div className="border border-bambu-dark-tertiary rounded-lg overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-bambu-dark-secondary text-left text-bambu-gray">
                <tr>
                  <th className="px-3 py-2 w-10">
                    <input
                      type="checkbox"
                      checked={allSelected}
                      ref={(el) => {
                        if (el) el.indeterminate = someSelected;
                      }}
                      onChange={toggleAll}
                      aria-label={t('libraryTrash.selectAll')}
                      className="accent-bambu-green rounded border-bambu-dark-tertiary cursor-pointer"
                    />
                  </th>
                  <th className="px-3 py-2 w-14" aria-label={t('libraryTrash.col.preview', { defaultValue: 'Preview' })} />
                  <th className="px-3 py-2 font-medium">{t('libraryTrash.col.filename')}</th>
                  <th className="px-3 py-2 font-medium">{t('libraryTrash.col.folder')}</th>
                  <th className="px-3 py-2 font-medium text-right">{t('libraryTrash.col.size')}</th>
                  <th className="px-3 py-2 font-medium whitespace-nowrap">{t('libraryTrash.col.deleted')}</th>
                  <th className="px-3 py-2 font-medium whitespace-nowrap">{t('libraryTrash.col.autoPurge')}</th>
                  {isAdmin && <th className="px-3 py-2 font-medium">{t('libraryTrash.col.owner')}</th>}
                  <th className="px-3 py-2 font-medium text-right">{t('libraryTrash.col.actions')}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-bambu-dark-tertiary">
                {items.map((item) => (
                  <tr key={item.id} className="hover:bg-bambu-dark-secondary/50">
                    <td className="px-3 py-2">
                      <input
                        type="checkbox"
                        checked={selected.has(item.id)}
                        onChange={() => toggleOne(item.id)}
                        aria-label={t('libraryTrash.selectOne', { filename: item.filename })}
                        className="accent-bambu-green rounded border-bambu-dark-tertiary cursor-pointer"
                      />
                    </td>
                    <td className="px-3 py-2">
                      {/* Thumbnail preview — fixed 10×10 tile so a long
                          filename column doesn't reflow when some rows
                          have a thumb and others don't. Backend serves
                          ``/library/files/{id}/thumbnail`` for trashed
                          rows too (lookup is by id, no deleted_at gate). */}
                      <div className="w-10 h-10 rounded bg-bambu-dark border border-bambu-dark-tertiary overflow-hidden flex items-center justify-center">
                        {item.thumbnail_path ? (
                          <QueuedImg
                            src={api.getLibraryFileThumbnailUrl(item.id)}
                            alt=""
                            className="w-full h-full object-contain"
                            onError={(e) => {
                              (e.currentTarget as HTMLImageElement).style.display = 'none';
                            }}
                          />
                        ) : (
                          <ImageOff className="w-4 h-4 text-bambu-gray/50" aria-hidden />
                        )}
                      </div>
                    </td>
                    <td
                      className="px-3 py-2 text-white truncate max-w-md"
                      data-hint={item.filename}
                    >
                      {item.filename}
                    </td>
                    <td className="px-3 py-2 text-bambu-gray">{item.folder_name ?? '–'}</td>
                    <td className="px-3 py-2 text-right text-bambu-gray tabular-nums whitespace-nowrap">
                      {formatFileSize(item.file_size)}
                    </td>
                    <td className="px-3 py-2 text-bambu-gray whitespace-nowrap">
                      {formatDeletedAt(item.deleted_at)}
                    </td>
                    <td className="px-3 py-2 text-bambu-gray whitespace-nowrap">
                      <span data-hint={formatDeletedAt(item.auto_purge_at)}>
                        {t('libraryTrash.autoPurgeIn', { when: formatRelativeDays(item.auto_purge_at, t) })}
                      </span>
                    </td>
                    {isAdmin && (
                      <td className="px-3 py-2 text-bambu-gray">
                        {item.created_by_username ?? '–'}
                      </td>
                    )}
                    <td className="px-3 py-2 text-right whitespace-nowrap">
                      <button
                        onClick={() => beginRestore([item.id])}
                        disabled={bulkRestoreMutation.isPending || checkingRestore}
                        className="inline-flex items-center gap-1 px-2 py-1 text-xs text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300"
                      >
                        <RotateCcw className="w-3.5 h-3.5" />
                        {t('libraryTrash.restore')}
                      </button>
                      <button
                        onClick={() => setPending({ type: 'delete', id: item.id, filename: item.filename })}
                        disabled={deleteMutation.isPending}
                        className="inline-flex items-center gap-1 px-2 py-1 text-xs text-red-700 dark:text-red-400 hover:text-red-800 dark:hover:text-red-300 ml-2"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                        {t('libraryTrash.purgeNow')}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {pending && (
        <ConfirmModal
          onCancel={() => setPending(null)}
          onConfirm={handleConfirm}
          title={
            pending.type === 'delete'
              ? t('libraryTrash.confirm.purgeTitle')
              : pending.type === 'bulkDelete'
                ? t('libraryTrash.confirm.bulkPurgeTitle')
                : t('libraryTrash.confirm.emptyTitle')
          }
          message={
            pending.type === 'delete'
              ? t('libraryTrash.confirm.purgeBody', { filename: pending.filename })
              : pending.type === 'bulkDelete'
                ? t('libraryTrash.confirm.bulkPurgeBody', { count: pending.count })
                : t('libraryTrash.confirm.emptyBody', { count: items.length })
          }
          confirmText={t('libraryTrash.confirm.cta')}
          variant="danger"
        />
      )}

      {trashQuery.isError && (
        <div className="mt-4 text-sm text-red-700 dark:text-red-400">
          {(trashQuery.error as Error | null)?.message ?? t('libraryTrash.loadError')}
          <Button variant="secondary" onClick={() => navigate('/files')} className="ml-3">
            {t('libraryTrash.backToFiles')}
          </Button>
        </div>
      )}

      {restoreConflicts && (
        <RestoreDuplicateDialog
          conflicts={restoreConflicts.conflicts}
          cleanCount={restoreConflicts.ids.length - restoreConflicts.conflicts.length}
          busy={bulkRestoreMutation.isPending}
          onRestoreAll={() => {
            bulkRestoreMutation.mutate(restoreConflicts.ids);
            setRestoreConflicts(null);
          }}
          onSkipDuplicates={() => {
            const conflicting = new Set(restoreConflicts.conflicts.map((c) => c.id));
            bulkRestoreMutation.mutate(restoreConflicts.ids.filter((id) => !conflicting.has(id)));
            setRestoreConflicts(null);
          }}
          onCancel={() => setRestoreConflicts(null)}
        />
      )}
    </div>
  );
}
