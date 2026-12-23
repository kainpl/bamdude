import { useEffect, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import type { DrukArmyRequestFilters } from '../../api/client';
import { Button } from '../Button';
import { Collapsible } from '../Collapsible';
import { FILTER_KEYS, SIZE_MAX, type ChosenFilters, type FilterKey } from './filterKeys';
import { DRUKARMY_COLORS, DRUKARMY_DIFFICULTIES, DRUKARMY_NOZZLES, useLabels } from './requestText';

interface Option {
  value: string;
  label: string;
  count?: number | null;
  disabled?: boolean;
}

/** A size typed here goes to the address on Enter or on leaving the field. */
function SizeInput({ value, label, onCommit }: { value: string; label: string; onCommit: (value: string) => void }) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => {
    const next = /^[0-9]{1,5}$/.test(draft.trim()) ? String(Math.min(Number(draft), SIZE_MAX)) : '';
    setDraft(next);
    if (next !== value) onCommit(next);
  };
  return (
    <input
      type="text"
      inputMode="numeric"
      value={draft}
      aria-label={label}
      placeholder={label}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => event.key === 'Enter' && commit()}
      className="w-full min-w-0 px-2 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded text-sm text-white focus:border-bambu-green focus:outline-none"
    />
  );
}

/**
 * What DrukArmy's own site narrows its requests by. The choice lives in the address, so this
 * only reads it (`chosen`) and says what it becomes (`onChange`).
 */
export function RequestFilters({
  available,
  loading,
  chosen,
  onChange,
  onReset,
}: {
  available: DrukArmyRequestFilters | undefined;
  /** DrukArmy may count for several seconds: the panel says that more of it is coming. */
  loading: boolean;
  chosen: ChosenFilters;
  onChange: (key: FilterKey, values: string[]) => void;
  onReset: () => void;
}) {
  const { t } = useTranslation();
  const label = useLabels();

  const box = (key: FilterKey, { value, label: text, count, disabled }: Option) => {
    const values = chosen[key];
    const checked = values.includes(value);
    return (
      <label key={value} className={`flex items-center gap-2 text-sm ${disabled && !checked ? 'text-bambu-gray' : 'text-white'}`}>
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled && !checked}
          onChange={() => onChange(key, checked ? values.filter((entry) => entry !== value) : [...values, value])}
        />
        <span className="min-w-0 break-words">{text}</span>
        {typeof count === 'number' && <span className="text-bambu-gray">{count}</span>}
      </label>
    );
  };
  const group = (title: string, content: ReactNode) => (
    <fieldset className="space-y-1.5">
      <legend className="text-sm font-medium text-bambu-gray mb-1.5">{title}</legend>
      {content}
    </fieldset>
  );
  /** A long list stays closed until it is wanted, or until something in it is chosen. */
  const longGroup = (key: FilterKey, title: string, options: Option[]) => (
    <Collapsible
      defaultOpen={chosen[key].length > 0}
      summary={<span className="text-sm font-medium text-bambu-gray">{title}</span>}
    >
      <div role="group" aria-label={title} className="space-y-1.5 pt-1.5">
        {options.map((option) => box(key, option))}
      </div>
    </Collapsible>
  );
  // What the address already asks for stays on the list, whatever the section offers now.
  const withChosen = (key: FilterKey, options: Option[]) => [
    ...options,
    ...chosen[key]
      .filter((value) => !options.some((option) => option.value === value))
      .map((value) => ({ value, label: value })),
  ];

  const materials = withChosen('material', (available?.materials ?? []).map(({ id, name, count }) => ({ value: String(id), label: name, count })));
  const printerTypes = withChosen(
    'printer_type',
    (available?.printer_types ?? []).map(({ name, count, available: owned }) => ({ value: name, label: name, count, disabled: !owned })),
  );
  const regions = withChosen('region', (available?.regions ?? []).map((value) => ({ value, label: value })));

  return (
    <div className="space-y-4 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary p-3">
      <div className="space-y-1.5">
        {box('quality_passed', { value: 'true', label: t('drukarmyRequests.filters.qualityPassed') })}
        {box('no_post_processing', { value: 'true', label: t('drukarmyRequests.filters.noPostProcessing') })}
      </div>
      {loading && (
        <p className="flex items-center gap-2 text-sm text-bambu-gray">
          <Loader2 className="w-4 h-4 animate-spin" />
          {t('common.loading')}
        </p>
      )}
      {materials.length > 0 && group(t('drukarmyRequests.facts.material'), materials.map((option) => box('material', option)))}
      {printerTypes.length > 0 &&
        group(t('drukarmyRequests.filters.printerType'), printerTypes.map((option) => box('printer_type', option)))}
      {group(
        t('drukarmyRequests.filters.modelSize'),
        <div className="flex items-center gap-2">
          <SizeInput value={chosen.size_min[0] ?? ''} label={t('drukarmyRequests.filters.from')} onCommit={(value) => onChange('size_min', value ? [value] : [])} />
          <span className="text-bambu-gray">–</span>
          <SizeInput value={chosen.size_max[0] ?? ''} label={t('drukarmyRequests.filters.to')} onCommit={(value) => onChange('size_max', value ? [value] : [])} />
        </div>,
      )}
      {group(
        t('drukarmyRequests.facts.difficulty'),
        DRUKARMY_DIFFICULTIES.map((value) => box('difficulty', { value, label: label.difficulty(value) })),
      )}
      {group(
        t('drukarmyRequests.facts.nozzle'),
        <div className="flex flex-wrap gap-x-4 gap-y-1.5">{DRUKARMY_NOZZLES.map((value) => box('nozzle', { value, label: value }))}</div>,
      )}
      {longGroup('color', t('drukarmyRequests.facts.color'), DRUKARMY_COLORS.map((value) => ({ value, label: label.color(value) })))}
      {regions.length > 0 && longGroup('region', t('drukarmyRequests.filters.region'), regions)}
      {FILTER_KEYS.some((key) => chosen[key].length > 0) && (
        <Button size="sm" variant="secondary" onClick={onReset} className="w-full">
          {t('drukarmyRequests.filters.reset')}
        </Button>
      )}
    </div>
  );
}
