import { useId } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { NumberInput } from './NumberInput';
import { inheritedLoad, MAX_LOAD } from './settings/staggerLoadRules';

/** A printer's own load in the staggered-start groups. Empty inherits, and the placeholder says what. */
export function StaggerLoadField({ model, value, onChange }: {
  model: string | null | undefined;
  value: number | null | undefined;
  onChange: (value: number | null) => void;
}) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const id = useId();
  // Whoever may not read the settings still sets the number, without seeing what it replaces.
  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: api.getSettings, enabled: hasPermission('settings:read') });
  const inherited = settings ? inheritedLoad(model, settings.stagger_model_loads, settings.stagger_default_load ?? 1) : null;
  return (
    <div>
      <label htmlFor={id} className="block text-sm font-medium text-bambu-gray mb-1">{t('printers.modal.staggerLoad')}</label>
      <div className="flex items-center gap-2">
        <NumberInput id={id} allowEmpty integer min={1} max={MAX_LOAD} value={value} placeholder={inherited === null ? '–' : String(inherited)} onChange={onChange}
          className="w-24 px-3 py-1.5 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:ring-1 focus:ring-bambu-green" />
        <span className="text-xs text-bambu-gray">{t('printers.modal.staggerLoadHint')}</span>
      </div>
    </div>
  );
}
