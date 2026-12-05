import { useId } from 'react';
import { useTranslation } from 'react-i18next';
import type { BugReportEnvironment, EnvironmentSurvey as Survey } from '../../api/client';
import { Select } from '../Select';
import type { SurveyChoiceField as ChoiceField } from './reportFields';

const CHOICES: Record<ChoiceField, readonly string[]> = {
  install_method: ['compose', 'docker_run', 'panel', 'windows_installer', 'install_script', 'git_clone', 'other'],
  host: ['linux', 'nas', 'unraid', 'proxmox', 'arm_sbc', 'windows', 'macos', 'other'],
  front: ['none', 'reverse_proxy', 'tunnel', 'vpn', 'other'],
  database_location: ['same_host', 'lan_server', 'managed_cloud', 'other'],
};

const OTHER_MAX = 200;
const NOTES_MAX = 1000;

const inputClass =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white placeholder-bambu-gray-dark focus:border-bambu-green focus:outline-none';

interface EnvironmentSurveyProps {
  value: Survey;
  onChange: (next: Survey) => void;
  detected: BugReportEnvironment | undefined;
}

export function EnvironmentSurvey({ value, onChange, detected }: EnvironmentSurveyProps) {
  const { t } = useTranslation();
  const id = useId();

  const set = (patch: Survey) => onChange({ ...value, ...patch });

  const choice = (field: ChoiceField) => {
    const label = t(`bugReport.environment.${field}.label`);
    const selectId = `${id}-${field}`;
    const otherKey = `${field}_other` as keyof Survey;
    return (
      <div key={field}>
        <label htmlFor={selectId} className="block text-xs text-bambu-gray mb-1">
          {label}
        </label>
        <Select
          id={selectId}
          className="w-full"
          value={value[field] ?? ''}
          onChange={(e) => set({ [field]: e.target.value || undefined } as Survey)}
        >
          <option value="">{t('bugReport.environment.notAnswered')}</option>
          {CHOICES[field].map((option) => (
            <option key={option} value={option}>
              {t(`bugReport.environment.${field}.${option}`)}
            </option>
          ))}
        </Select>
        {value[field] === 'other' && (
          <input
            type="text"
            aria-label={t('bugReport.environment.otherLabel', { field: label })}
            placeholder={t('bugReport.environment.otherPlaceholder')}
            maxLength={OTHER_MAX}
            value={value[otherKey] ?? ''}
            onChange={(e) => set({ [otherKey]: e.target.value } as Survey)}
            className={`${inputClass} mt-1`}
          />
        )}
      </div>
    );
  };

  return (
    <fieldset className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
      <legend className="px-1 text-sm text-bambu-gray">{t('bugReport.environment.title')}</legend>
      <p className="text-xs text-bambu-gray-dark">{t('bugReport.environment.intro')}</p>
      {detected && (
        <p className="text-xs text-bambu-gray-light">
          {t('bugReport.environment.detected', {
            database: t(`bugReport.environment.databaseMode.${detected.database_mode}`),
            container: detected.container.in_container
              ? t('bugReport.environment.inContainer', {
                  runtime: detected.container.runtime ?? t('bugReport.environment.unknownRuntime'),
                })
              : t('bugReport.environment.noContainer'),
            os: `${detected.os.platform} ${detected.os.release} (${detected.os.architecture})`,
          })}
        </p>
      )}
      {choice('install_method')}
      {choice('host')}
      {choice('front')}
      {detected?.database_mode === 'external_postgres' && choice('database_location')}
      <div>
        <label htmlFor={`${id}-notes`} className="block text-xs text-bambu-gray mb-1">
          {t('bugReport.environment.notes')}
        </label>
        <textarea
          id={`${id}-notes`}
          rows={2}
          maxLength={NOTES_MAX}
          value={value.notes ?? ''}
          onChange={(e) => set({ notes: e.target.value })}
          className={`${inputClass} resize-vertical`}
        />
      </div>
    </fieldset>
  );
}
