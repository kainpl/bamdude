/**
 * The printer models something is for — a maintenance type, a downtime cause:
 * chips of the models picked, each with its remove button, and a select that
 * adds one. `*` is every model: picking it replaces the rest, and picking a
 * model replaces it (a list that must never be empty can still be narrowed).
 * The names come from the macro meta's model map (code → name), the one list
 * the backend accepts.
 */
import { X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Select } from './Select';

interface Props {
  value: string[];
  onChange: (models: string[]) => void;
  /** Model code → display name (`MacroMeta.printer_models`); `*` among them is skipped. */
  models: Record<string, string> | undefined;
  size?: 'sm' | 'md';
  disabled?: boolean;
  /** The select's accessible name when no visible label points at it. */
  ariaLabel?: string;
  id?: string;
}

export function PrinterModelsField({ value, onChange, models, size = 'md', disabled = false, ariaLabel, id }: Props) {
  const { t } = useTranslation();
  const name = (code: string) => (code === '*' ? t('maintenance.allModels') : models?.[code] || code);
  const every = value.includes('*');

  const add = (code: string) => {
    if (!code) return;
    if (code === '*') onChange(['*']);
    else if (!value.includes(code)) onChange([...value.filter((model) => model !== '*'), code]);
  };

  return (
    <div className="space-y-1.5">
      {value.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {value.map((code) => (
            <span key={code} className="text-xs px-1.5 py-0.5 bg-bambu-dark-tertiary text-white rounded flex items-center gap-1">
              {name(code)}
              <button
                type="button"
                disabled={disabled}
                onClick={() => onChange(value.filter((model) => model !== code))}
                aria-label={t('maintenance.removeModel', { model: name(code) })}
                className="hover:text-red-600 dark:hover:text-red-400 transition-colors disabled:opacity-50"
              >
                <X className="w-3 h-3" />
              </button>
            </span>
          ))}
        </div>
      )}
      <Select
        id={id}
        size={size}
        className="w-full"
        value=""
        disabled={disabled}
        aria-label={ariaLabel}
        onChange={(e) => add(e.target.value)}
      >
        <option value="">{t('maintenance.addModel')}</option>
        <option value="*" disabled={every}>{t('maintenance.allModels')}</option>
        {models &&
          Object.entries(models)
            .filter(([code]) => code !== '*')
            .map(([code, label]) => (
              <option key={code} value={code} disabled={value.includes(code)}>
                {label}
              </option>
            ))}
      </Select>
    </div>
  );
}
