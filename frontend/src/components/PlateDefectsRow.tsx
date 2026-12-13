import { Check, Loader2, PackageX } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { PlateDefects } from '../hooks/usePlateDefects';
import { DefectsFields } from './DefectsFields';

/**
 * The collapsed «Defects in this print» row drawn above a «Clear plate» /
 * «Repeat print» pair; renders nothing until the print can be graded. The
 * state lives in `hooks/usePlateDefects`, so the pair's mutations can carry
 * the numbers the row collected.
 */
export function PlateDefectsRow({ defects, className = '', compact = false }: { defects: PlateDefects; className?: string; compact?: boolean }) {
  const { t } = useTranslation();
  const { waiting } = defects;
  if (!waiting || !defects.gradable) return null;
  // The result is recorded – here, in Archives or by the bot: the row only says so. A later
  // change goes through the archive, not through counters beside the plate.
  if (defects.confirmed) {
    return (
      <div className={className}>
        <div className="flex items-center">
          <span className="ml-auto inline-flex items-center gap-1 text-xs text-bambu-green" data-testid="plate-defects-confirmed">
            <Check className="w-3.5 h-3.5" />
            {t('queue.defects.confirmed')}
          </span>
        </div>
      </div>
    );
  }
  return (
    <div className={className}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button
          type="button"
          onClick={defects.toggle}
          data-testid="plate-defects-toggle"
          aria-expanded={defects.open}
          className={`inline-flex items-center gap-1 rounded border border-amber-500/40 px-1.5 py-0.5 text-xs text-amber-700 hover:bg-amber-500/10 dark:text-amber-400 ${defects.open ? 'bg-amber-500/10' : ''}`}
        >
          <PackageX className="w-3.5 h-3.5" />
          {defects.shown > 0
            ? t('queue.defects.toggleWithCount', { count: defects.shown })
            : t('queue.defects.toggle')}
        </button>
        {/* The result, recorded now — the bot's «No defects» / «Defects…»; the plate still waits for its answer. */}
        {defects.canConfirm && (
          <button
            type="button"
            onClick={defects.confirm}
            disabled={defects.confirming}
            data-testid="plate-defects-confirm"
            className="ml-auto inline-flex items-center gap-1 rounded border border-bambu-green/40 px-1.5 py-0.5 text-xs font-medium text-bambu-green hover:bg-bambu-green/10 disabled:opacity-50"
          >
            {defects.confirming ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Check className="w-3.5 h-3.5" />}
            {defects.shown > 0
              ? t('queue.defects.confirmCount', { count: defects.shown })
              : t('queue.defects.confirmNone')}
          </button>
        )}
      </div>
      {defects.open && (
        <div className="mt-2" data-testid="plate-defects-fields">
          <DefectsFields
            parts={waiting.parts}
            values={defects.values}
            onChange={defects.setPart}
            quantity={waiting.quantity}
            flat={defects.flat}
            onFlatChange={defects.setFlat}
            compact={compact}
          />
        </div>
      )}
    </div>
  );
}
