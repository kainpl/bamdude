import { formatDuration, type TranslateFunction } from '../../utils/date';

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

/** A long stretch of time in the reader's words: days and hours past a day, hours and minutes below it. */
export function formatLongDuration(seconds: number | null | undefined, t: TranslateFunction): string {
  if (seconds == null || seconds < 0) return '–';
  const days = Math.floor(seconds / 86_400);
  if (days === 0) return formatDuration(seconds, t);
  return t('units.daysHours', { days, hours: Math.floor((seconds % 86_400) / 3600) });
}
