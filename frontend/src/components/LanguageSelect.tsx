import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Globe } from 'lucide-react';
import { api } from '../api/client';
import { availableLanguages, getInterfaceLanguage, setInterfaceLanguage } from '../i18n/languages';
import { Select } from './Select';

const SYSTEM = '';

/**
 * The interface language of this browser. Needs no permission and never writes
 * the system language (Settings > General): it keeps the choice in this
 * browser, and «As the system» returns it to the system language.
 */
export function LanguageSelect({ id }: { id: string }) {
  const { t, i18n } = useTranslation();
  const [choice, setChoice] = useState<string>(() => getInterfaceLanguage() ?? SYSTEM);
  const { data: preferences } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 5 * 60 * 1000,
  });
  const systemLanguage = preferences?.language;
  const systemName = availableLanguages.find((lang) => lang.code === systemLanguage)?.nativeName;

  return (
    <div>
      <label htmlFor={id} className="flex items-center gap-1 text-xs text-bambu-gray mb-1">
        <Globe className="w-3.5 h-3.5" />
        {t('languageMenu.label')}
      </label>
      <Select
        id={id}
        className="w-full"
        value={choice}
        onChange={(e) => {
          const code = e.target.value;
          setChoice(code);
          setInterfaceLanguage(code || null);
          const next = code || systemLanguage;
          if (next && next !== i18n.language) void i18n.changeLanguage(next);
        }}
      >
        <option value={SYSTEM}>
          {systemName ? t('languageMenu.followSystemNamed', { language: systemName }) : t('languageMenu.followSystem')}
        </option>
        {availableLanguages.map((lang) => (
          <option key={lang.code} value={lang.code}>
            {lang.nativeName}
          </option>
        ))}
      </Select>
      <p className="text-xs text-bambu-gray mt-1">{t('languageMenu.description')}</p>
    </div>
  );
}
