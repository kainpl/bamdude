import type { AutoQueueItem, PrintQueueItem } from '../../api/client';
import type { TimeFormat } from '../../utils/date';

/** What a queue row is called: its archive, its library file, or its number. */
export function rowName(item: PrintQueueItem | AutoQueueItem): string {
  return item.archive_name || item.library_file_name || `#${item.id}`;
}

/** What a batch of copies is called: its row's name without the file's extension. */
export function batchName(item: PrintQueueItem | AutoQueueItem): string {
  return rowName(item).replace(/(\.gcode)?\.3mf$|\.gcode$/i, '');
}

/** A clock time, with the weekday when it is not today. */
export function clockTime(ms: number, timeFormat: TimeFormat): string {
  const date = new Date(ms);
  const options: Intl.DateTimeFormatOptions = { hour: '2-digit', minute: '2-digit' };
  if (timeFormat === '12h') options.hour12 = true;
  if (timeFormat === '24h') options.hour12 = false;
  const time = date.toLocaleTimeString([], options);
  const today = new Date();
  if (date.toDateString() === today.toDateString()) return time;
  return `${date.toLocaleDateString([], { weekday: 'short' })} ${time}`;
}
