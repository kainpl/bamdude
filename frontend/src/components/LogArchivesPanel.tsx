import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { Download, Trash2, Loader2 } from 'lucide-react';
import { supportApi } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';
import { Button } from './Button';
import { Card } from './Card';

/**
 * Downloads a snapshot of the live log and manages rotated daily archives.
 * The current file is listed first and cannot be deleted from this panel.
 *
 * Operator-facing rationale: deleting via the UI saves a shell session
 * into the container; downloading streams the raw text file (no zip
 * wrap so ``less`` / ``grep`` work directly).
 */
export function LogArchivesPanel() {
  const { t } = useTranslation();
  const { showToast } = useToast();
  const canDelete = useAuth().hasPermission('settings:update');
  const queryClient = useQueryClient();
  const [pendingDelete, setPendingDelete] = useState<string | null>(null);
  const [downloadingFile, setDownloadingFile] = useState<string | null>(null);

  const { data, isLoading, refetch, isFetching } = useQuery({
    queryKey: ['log-archives'],
    queryFn: () => supportApi.listLogArchives(),
    staleTime: 30 * 1000,
  });

  const deleteMutation = useMutation({
    mutationFn: (filename: string) => supportApi.deleteLogArchive(filename),
    onSuccess: (_, filename) => {
      showToast(t('logArchives.deleted', { filename, defaultValue: `Deleted ${filename}` }), 'success');
      queryClient.invalidateQueries({ queryKey: ['log-archives'] });
    },
    onError: (err: Error) => showToast(err.message, 'error'),
    onSettled: () => setPendingDelete(null),
  });

  const handleDownload = async (filename: string) => {
    setDownloadingFile(filename);
    try {
      await supportApi.downloadLogArchive(filename);
    } catch (err) {
      showToast(err instanceof Error ? err.message : String(err), 'error');
    } finally {
      setDownloadingFile(null);
    }
  };

  const formatBytes = (b: number): string => {
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    return `${(b / 1024 / 1024).toFixed(1)} MB`;
  };

  const archives = data?.archives ?? [];
  const files = data?.current ? [data.current, ...archives] : archives;

  return (
    <Card className="p-4 text-sm">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h2 className="text-sm font-semibold text-white">
          {t('logArchives.title', { defaultValue: 'Log Files' })}
        </h2>
        <Button variant="secondary" size="sm" onClick={() => refetch()} disabled={isFetching}>
          {t('common.refresh', { defaultValue: 'Refresh' })}
        </Button>
      </div>
      <p className="mb-3 text-xs text-bambu-gray">
        {t('logArchives.subtitle', {
          defaultValue: 'Download the current log or a daily archive. No restart needed.',
        })}
      </p>

      {isLoading ? (
        <div className="flex items-center justify-center py-8">
          <Loader2 className="w-5 h-5 animate-spin text-bambu-green" />
        </div>
      ) : files.length === 0 ? (
        <p className="text-sm text-bambu-gray py-4 text-center">
          {t('logArchives.empty', {
            defaultValue: 'No log files available.',
          })}
        </p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-xs text-bambu-gray border-b border-bambu-dark-tertiary">
              <tr>
                <th className="text-left py-2 px-2 font-medium">
                  {t('logArchives.filename', { defaultValue: 'Filename' })}
                </th>
                <th className="text-right py-2 px-2 font-medium">
                  {t('logArchives.size', { defaultValue: 'Size' })}
                </th>
                <th className="text-left py-2 px-2 font-medium">
                  {t('logArchives.modified', { defaultValue: 'Modified' })}
                </th>
                <th className="text-right py-2 px-2 font-medium">
                  {t('common.actions', { defaultValue: 'Actions' })}
                </th>
              </tr>
            </thead>
            <tbody>
              {files.map((a) => {
                const isCurrent = a.filename === 'bamdude.log';
                const isDownloading = downloadingFile === a.filename;
                const isDeleting = deleteMutation.isPending && deleteMutation.variables === a.filename;
                const confirming = pendingDelete === a.filename;
                return (
                  <tr
                    key={a.filename}
                    className="border-b border-bambu-dark-tertiary/50 last:border-b-0 hover:bg-bambu-dark/30"
                  >
                    <td className="py-2 px-2 font-mono text-xs text-white">
                      {a.filename}
                      {isCurrent && (
                        <span className="ml-2 font-sans text-bambu-green">
                          {t('logArchives.current')}
                        </span>
                      )}
                    </td>
                    <td className="py-2 px-2 text-right text-bambu-gray tabular-nums">
                      {formatBytes(a.size_bytes)}
                    </td>
                    <td className="py-2 px-2 text-bambu-gray text-xs">
                      {new Date(a.mtime).toLocaleString()}
                    </td>
                    <td className="py-2 px-2 text-right">
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => handleDownload(a.filename)}
                          disabled={downloadingFile !== null}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors disabled:opacity-50"
                          data-hint={isCurrent ? t('logArchives.currentHint') : t('common.download', { defaultValue: 'Download' })}
                          aria-label={t('common.download', { defaultValue: 'Download' })}
                        >
                          {isDownloading ? (
                            <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          ) : (
                            <Download className="w-3.5 h-3.5" />
                          )}
                          {isCurrent && t('common.download')}
                        </button>
                        {!isCurrent && canDelete && (confirming ? (
                          <>
                            <button
                              type="button"
                              onClick={() => deleteMutation.mutate(a.filename)}
                              disabled={isDeleting}
                              className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-red-600 dark:text-red-400 hover:text-red-700 dark:hover:text-red-300 hover:bg-red-50 dark:hover:bg-red-500/10 transition-colors disabled:opacity-50"
                            >
                              {isDeleting ? (
                                <Loader2 className="w-3.5 h-3.5 animate-spin" />
                              ) : (
                                t('common.confirm', { defaultValue: 'Confirm' })
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={() => setPendingDelete(null)}
                              className="px-2 py-1 rounded text-xs text-bambu-gray hover:text-white"
                            >
                              {t('common.cancel', { defaultValue: 'Cancel' })}
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setPendingDelete(a.filename)}
                            className="inline-flex items-center gap-1 px-2 py-1 rounded text-xs text-bambu-gray hover:text-red-700 dark:hover:text-red-400 hover:bg-red-500/10 transition-colors"
                            aria-label={t('common.delete', { defaultValue: 'Delete' })} data-hint={t('common.delete', { defaultValue: 'Delete' })}
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        ))}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
