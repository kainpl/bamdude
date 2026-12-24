import { useRef, type ReactNode } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { DownloadCloud, FileUp } from 'lucide-react';

import { api, type Archive } from '../api/client';
import type { ContextMenuItem } from '../components/ContextMenu';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { forgetSliceSource } from '../utils/sliceSourceQueries';

/**
 * The two ways to complete an archive that has no print file: ask the printer once more, or give the sliced
 * 3MF oneself. The menu items (none for an archive with its file) and the file picker one of them opens,
 * for the card and the list row alike.
 */
export function useMissingPrintFile(archive: Archive): { menuItems: ContextMenuItem[]; fileInput: ReactNode } {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const { hasPermission, canModify } = useAuth();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);

  const retry = useMutation({
    mutationFn: () => api.retryArchiveDownload(archive.id),
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      if (data.status === 'recovered') showToast(t('archives.toast.downloadRecovered'));
      // Not an error — another retry is already running.
      else if (data.status === 'in_progress') showToast(t('archives.toast.downloadRetryInProgress'), 'info');
      else showToast(data.message || t('archives.toast.downloadRetryFailed'), 'error');
    },
    onError: (error: Error) => showToast(error.message || t('archives.toast.downloadRetryFailed'), 'error'),
  });
  const attach = useMutation({
    mutationFn: (file: File) => api.attachPrintFile(archive.id, file),
    onSuccess: (data) => {
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      forgetSliceSource(queryClient, archive.id);
      showToast(t('archives.toast.printFileAttached', { filename: data.filename }));
    },
    onError: (error: Error) => {
      queryClient.invalidateQueries({ queryKey: ['archives'] });
      showToast(error.message || t('archives.toast.failedAttachPrintFile'), 'error');
    },
  });

  if (archive.file_path) return { menuItems: [], fileInput: null };

  const mayRetry = hasPermission('archives:update_all');
  const mayAttach = canModify('archives', 'update', archive.created_by_id);
  return {
    menuItems: [
      {
        label: t('archives.menu.retryDownload'),
        icon: <DownloadCloud className="w-4 h-4" />,
        onClick: () => retry.mutate(),
        disabled: retry.isPending || !mayRetry,
        title: mayRetry ? undefined : t('archives.permission.noUpdateArchives'),
      },
      {
        label: t('archives.menu.attachPrintFile'),
        icon: <FileUp className="w-4 h-4" />,
        onClick: () => input.current?.click(),
        disabled: attach.isPending || !mayAttach,
        title: mayAttach ? undefined : t('archives.permission.noUpdateArchives'),
      },
    ],
    fileInput: (
      <input
        ref={input}
        type="file"
        accept=".3mf"
        className="hidden"
        aria-label={t('archives.menu.attachPrintFile')}
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = '';
          if (file) attach.mutate(file);
        }}
      />
    ),
  };
}
