/**
 * The date period a page is read for — one picker for Stats and Archives.
 * Its state and days are `utils/period` (kept by `hooks/usePeriodState`).
 */

import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Calendar, ChevronDown } from 'lucide-react';
import { Button } from './Button';
import { localToday } from '../utils/statsDateRange';
import { PERIOD_PRESETS, type PeriodState } from '../utils/period';

export function PeriodPicker({ value, onChange }: { value: PeriodState; onChange: (state: PeriodState) => void }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const fromId = useId();
  const toId = useId();

  return (
    <div className="relative">
      <Button variant="outline" onClick={() => setOpen(!open)}>
        <Calendar className="w-4 h-4" />
        {t(`common.period.${value.preset}`)}
        <ChevronDown className="w-3 h-3" />
      </Button>

      {open && (
        <>
          {/* not-a-modal: popover */}
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-1 w-64 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl z-20 p-2">
            {PERIOD_PRESETS.map((preset) => (
              <button
                key={preset}
                className={`w-full px-3 py-2 text-left text-sm rounded-md transition-colors ${
                  value.preset === preset
                    ? 'bg-bambu-green text-white'
                    : 'text-white hover:bg-bambu-dark-tertiary'
                }`}
                onClick={() => {
                  onChange({ preset });
                  setOpen(false);
                }}
              >
                {t(`common.period.${preset}`)}
              </button>
            ))}

            <div className="border-t border-bambu-dark-tertiary my-2" />

            <button
              className={`w-full px-3 py-2 text-left text-sm rounded-md transition-colors ${
                value.preset === 'custom'
                  ? 'bg-bambu-green text-white'
                  : 'text-white hover:bg-bambu-dark-tertiary'
              }`}
              onClick={() => onChange({ ...value, preset: 'custom' })}
            >
              {t('common.period.custom')}
            </button>

            {value.preset === 'custom' && (
              <div className="mt-2 px-1 pb-1 space-y-2">
                <div>
                  <label htmlFor={fromId} className="text-xs text-bambu-gray block mb-1">{t('common.period.from')}</label>
                  <input
                    id={fromId}
                    type="date"
                    value={value.dateFrom || ''}
                    max={value.dateTo || localToday()}
                    onChange={(e) => onChange({ ...value, dateFrom: e.target.value || undefined })}
                    className="w-full bg-bambu-dark border border-bambu-dark-tertiary rounded-md px-3 py-1.5 text-sm text-white"
                  />
                </div>
                <div>
                  <label htmlFor={toId} className="text-xs text-bambu-gray block mb-1">{t('common.period.to')}</label>
                  <input
                    id={toId}
                    type="date"
                    value={value.dateTo || ''}
                    min={value.dateFrom}
                    max={localToday()}
                    onChange={(e) => onChange({ ...value, dateTo: e.target.value || undefined })}
                    className="w-full bg-bambu-dark border border-bambu-dark-tertiary rounded-md px-3 py-1.5 text-sm text-white"
                  />
                </div>
                <Button variant="primary" onClick={() => setOpen(false)} className="w-full">
                  {t('common.apply')}
                </Button>
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
