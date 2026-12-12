import i18n from 'i18next';
import { initReactI18next } from 'react-i18next';
import LanguageDetector from 'i18next-browser-languagedetector';

// Import translations directly for bundling
import en from './locales/en';
import uk from './locales/uk';
import { getInterfaceLanguage } from './languages';

const resources = {
  en: { translation: en },
  uk: { translation: uk },
};

/** Keep `<html lang>` on the language in use. Left at "en", a page shown in
 *  Ukrainian was announced as English and the browser offered to translate it,
 *  and a translated page crashes on React's next update. */
export function syncHtmlLang(language: string | undefined) {
  if (typeof document === 'undefined' || !language) return;
  document.documentElement.lang = language;
}
i18n.on('languageChanged', syncHtmlLang);

i18n
  .use(LanguageDetector)
  .use(initReactI18next)
  .init({
    resources,
    // A language this browser's person chose wins over detection; without one
    // the app follows the system language once it is read (App.tsx LanguageSync).
    lng: getInterfaceLanguage() ?? undefined,
    fallbackLng: 'en',
    supportedLngs: ['en', 'uk'],

    detection: {
      // Order of detection methods
      order: ['localStorage', 'navigator', 'htmlTag'],
      // Key to use in localStorage
      lookupLocalStorage: 'bambutrack_language',
      // Cache user language
      caches: ['localStorage'],
    },

    interpolation: {
      escapeValue: false, // React already escapes
    },

    react: {
      useSuspense: false,
    },
  });

export default i18n;
