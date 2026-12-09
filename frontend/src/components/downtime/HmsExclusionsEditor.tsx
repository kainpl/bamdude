/**
 * The farm's list of HMS codes that open no downtime record. The server checks
 * a pattern's shape and refuses a duplicate; its reason is shown as it comes.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Plus, Trash2 } from 'lucide-react';
import { api } from '../../api/client';
import type { DowntimeHmsExclusion } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../contexts/ToastContext';
import { Card, CardContent } from '../Card';
import { Button } from '../Button';
import { DOWNTIME_FIELD } from './causes';

const KEY = ['downtime', 'hms-exclusions'] as const;

export function HmsExclusionsEditor() {
  const { t } = useTranslation();
  // A row's own note, else the catalogue's text of a code it matches -- an example when the
  // pattern covers several codes.
  const rowText = (row: DowntimeHmsExclusion): string | null => {
    if (row.note) return row.note;
    if (!row.description) return null;
    return row.pattern.includes('?') ? t('downtime.hms.example', { text: row.description }) : row.description;
  };
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();
  const canAdd = hasPermission('maintenance:update');
  const canRemove = hasPermission('maintenance:delete');
  const [pattern, setPattern] = useState('');
  const [note, setNote] = useState('');
  const [error, setError] = useState<string | null>(null);

  const { data: rows, isLoading } = useQuery({ queryKey: KEY, queryFn: api.getDowntimeHmsExclusions });
  const refresh = () => void queryClient.invalidateQueries({ queryKey: KEY });

  const add = useMutation({
    mutationFn: () => api.addDowntimeHmsExclusion(pattern.trim(), note.trim() || null),
    onSuccess: () => {
      setPattern('');
      setNote('');
      setError(null);
      refresh();
      showToast(t('downtime.hms.added'), 'success');
    },
    onError: (e: Error) => setError(e.message),
  });
  const remove = useMutation({
    mutationFn: (id: number) => api.removeDowntimeHmsExclusion(id),
    onSuccess: refresh,
    onError: (e: Error) => showToast(e.message, 'error'),
  });

  return (
    <Card>
      <CardContent className="space-y-4">
        <h2 className="text-lg font-semibold text-white">{t('downtime.hms.title')}</h2>
        <p className="text-sm text-bambu-gray">{t('downtime.hms.intro')}</p>

        {canAdd && (
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (pattern.trim()) add.mutate();
            }}
          >
            <div className="w-48 space-y-1">
              <label htmlFor="downtime-hms-pattern" className="block text-xs text-bambu-gray">{t('downtime.hms.pattern')}</label>
              <input
                id="downtime-hms-pattern"
                type="text"
                value={pattern}
                maxLength={64}
                spellCheck={false}
                onChange={(e) => setPattern(e.target.value)}
                className={`${DOWNTIME_FIELD} font-mono`}
              />
            </div>
            <div className="min-w-[12rem] flex-1 space-y-1">
              <label htmlFor="downtime-hms-note" className="block text-xs text-bambu-gray">{t('downtime.hms.note')}</label>
              <input
                id="downtime-hms-note"
                type="text"
                value={note}
                maxLength={255}
                onChange={(e) => setNote(e.target.value)}
                className={DOWNTIME_FIELD}
              />
            </div>
            <Button type="submit" disabled={!pattern.trim() || add.isPending}>
              <Plus className="w-4 h-4" />
              {t('downtime.hms.add')}
            </Button>
          </form>
        )}
        {error && <p role="alert" className="text-sm text-red-700 dark:text-red-400">{error}</p>}

        {isLoading ? (
          <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
        ) : !rows || rows.length === 0 ? (
          <p className="text-sm text-bambu-gray">{t('downtime.hms.empty')}</p>
        ) : (
          <ul className="divide-y divide-bambu-dark-tertiary/50 rounded-lg border border-bambu-dark-tertiary">
            {rows.map((row) => (
              <li key={row.id} className="flex flex-wrap items-center gap-3 px-3 py-2 text-sm">
                <span className="font-mono text-white">{row.pattern}</span>
                {row.seeded && (
                  <span className="rounded bg-bambu-dark-tertiary px-1.5 py-0.5 text-xs text-bambu-gray">{t('downtime.hms.seeded')}</span>
                )}
                <span className="min-w-0 flex-1 break-words text-bambu-gray">{rowText(row)}</span>
                {canRemove && (
                  <button
                    type="button"
                    disabled={remove.isPending}
                    onClick={() => remove.mutate(row.id)}
                    aria-label={t('downtime.hms.remove', { pattern: row.pattern })}
                    data-hint={t('downtime.hms.remove', { pattern: row.pattern })}
                    className="rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark-tertiary hover:text-red-400 disabled:opacity-50"
                  >
                    <Trash2 className="w-4 h-4" />
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
