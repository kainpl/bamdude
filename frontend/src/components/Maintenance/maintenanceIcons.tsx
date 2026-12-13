/** The icon of a maintenance interval's unit, for the maintenance page and Settings → Maintenance. */
import { Calendar, Hash, Scale, Timer } from 'lucide-react';
import type { MaintenanceIntervalType } from '../../api/client';

/** The icon of an interval type: a calendar, a count of prints, a scale, or a timer for print hours. */
export function IntervalIcon({ type, className }: { type: MaintenanceIntervalType; className: string }) {
  if (type === 'days') return <Calendar className={className} />;
  if (type === 'prints') return <Hash className={className} />;
  if (type === 'grams') return <Scale className={className} />;
  return <Timer className={className} />;
}
