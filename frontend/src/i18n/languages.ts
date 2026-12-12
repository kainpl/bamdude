// Languages the interface can be shown in, and the language a person chose for
// this browser. No imports: the API client reads it too.

export const availableLanguages = [
  { code: 'en', name: 'English', nativeName: 'English' },
  { code: 'uk', name: 'Ukrainian', nativeName: 'Українська' },
];

// The person's own choice for this browser. Without it the interface follows
// the system language (Settings > General), which also writes notifications,
// the Telegram bot and everything else the server sends. With it, this browser
// keeps its language and the API answers refusals in it (X-BamDude-Language).
// i18next's own cache (`bambutrack_language`) cannot tell a choice from a
// detected language, so the choice has a key of its own.
const INTERFACE_LANGUAGE_KEY = 'bamdude_interface_language';

export function getInterfaceLanguage(): string | null {
  try {
    const code = localStorage.getItem(INTERFACE_LANGUAGE_KEY);
    return code && availableLanguages.some((lang) => lang.code === code) ? code : null;
  } catch {
    return null;
  }
}

/** `null` returns this browser to the system language. */
export function setInterfaceLanguage(code: string | null): void {
  try {
    if (code) localStorage.setItem(INTERFACE_LANGUAGE_KEY, code);
    else localStorage.removeItem(INTERFACE_LANGUAGE_KEY);
  } catch {
    // Storage refused (private mode): the choice lasts this page only.
  }
}
