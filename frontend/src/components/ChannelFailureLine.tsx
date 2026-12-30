import { useQuery } from '@tanstack/react-query';
import { AlertTriangle } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { api } from '../api/client';
import { formatDateTime, type DateFormat, type TimeFormat } from '../utils/date';

/** The failure of a channel or a chat, as both responses carry it: every field is null when nothing is failing. */
interface ChannelFailure {
  failing_since?: string | null;
  failure_last_at?: string | null;
  failure_reason?: string | null;
}

/** Whether a message really was lost: a bot that only stopped answering has its own words on the card. */
// eslint-disable-next-line react-refresh/only-export-components
export const hasLostMessage = (row: ChannelFailure): boolean => !!row.failing_since && !!row.failure_last_at;

/** Says on the card itself that the last message did not get through, and why. */
export function ChannelFailureLine({ row, className = '' }: { row: ChannelFailure; className?: string }) {
  const { t } = useTranslation();
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 60_000,
  });
  if (!hasLostMessage(row)) return null;

  const at = formatDateTime(
    row.failure_last_at,
    (settings?.time_format ?? 'system') as TimeFormat,
    (settings?.date_format ?? 'system') as DateFormat,
  );
  return (
    <div role="status" className={`px-2 py-1.5 bg-bambu-dark rounded-lg flex items-start gap-2 ${className}`}>
      <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0 text-status-error" />
      <div className="min-w-0">
        <p className="text-sm text-white">{t('notifications.lastNotDelivered', { date: at })}</p>
        {row.failure_reason && <p className="text-xs text-bambu-gray break-words">{row.failure_reason}</p>}
      </div>
    </div>
  );
}
