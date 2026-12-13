/**
 * What the maintenance page and Settings → Maintenance know about a task type:
 * its icon (by the name stored on the type) and how a counted interval
 * (prints, grams) is written.
 */
import type { ComponentType } from 'react';
import {
  Box,
  Cable,
  Calendar,
  CircleDot,
  Cog,
  Droplet,
  Fan,
  Filter,
  Flame,
  Layers,
  RefreshCw,
  Ruler,
  Settings,
  Sparkles,
  Square,
  Target,
  Thermometer,
  Timer,
  Wind,
  Wrench,
  Zap,
} from 'lucide-react';
import type { MaintenanceIntervalType } from '../../api/client';

// Icon mapping for maintenance types
export const iconMap: Record<string, ComponentType<{ className?: string }>> = {
  Droplet,
  Flame,
  Ruler,
  Sparkles,
  Square,
  Cable,
  Wrench,
  Calendar,
  Timer,
  Cog,
  Fan,
  Zap,
  Wind,
  Thermometer,
  Layers,
  Box,
  Target,
  RefreshCw,
  Settings,
  Filter,
  CircleDot,
};

export function getIcon(iconName: string | null) {
  if (!iconName) return Wrench;
  return iconMap[iconName] || Wrench;
}

type TFunction = (key: string, options?: Record<string, unknown>) => string;

// Counted from the printer's print and filament counters rather than a clock (N47).
export function isCountedType(type: MaintenanceIntervalType): boolean {
  return type === 'prints' || type === 'grams';
}

function formatGrams(value: number, t: TFunction): string {
  if (Math.abs(value) >= 1000) {
    const kg = value / 1000;
    return t('maintenance.kilograms', { value: Math.abs(kg) < 10 ? kg.toFixed(1) : Math.round(kg) });
  }
  return t('maintenance.grams', { value: Math.round(value) });
}

export function formatCount(value: number, type: MaintenanceIntervalType, t: TFunction): string {
  if (type === 'grams') return formatGrams(value, t);
  return t('maintenance.prints', { count: Math.round(value) });
}
