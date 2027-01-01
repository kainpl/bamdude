import { useCallback, useMemo } from 'react';
import DOMPurify from 'dompurify';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';

import type { DrukArmyRequest, DrukArmyText, DrukArmyUnorderedTake } from '../../api/client';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { formatDateOnly } from '../../utils/date';

export const DRUKARMY_COLORS = [
  'any',
  'dark',
  'light',
  'white',
  'black',
  'gray',
  'transparent',
  'khaky',
  'green',
  'brown',
  'blue',
  'light_blue',
  'red',
  'yellow',
  'orange',
  'purple',
  'indesc',
] as const;
export const DRUKARMY_DIFFICULTIES = ['unknown', 'easy', 'normal', 'hard'] as const;
export const DRUKARMY_NOZZLES = ['0.2', '0.4', '0.6', '0.8'] as const;

/** A DrukArmy text in this language, or in the other one when there is no translation. */
export function inLanguage(text: DrukArmyText, language: string): string | null {
  return language.startsWith('uk') ? text.uk ?? text.en : text.en ?? text.uk;
}

/** A DrukArmy text for the reader. */
export function usePick() {
  const { language } = useTranslation().i18n;
  return useCallback((text: DrukArmyText) => inLanguage(text, language), [language]);
}

/** What makes a variant of the product, as its name and value; a yes or no comes as `true` / `false`. */
export function useOptionWords() {
  const { t } = useTranslation();
  const pick = usePick();
  return ({ name, value }: DrukArmyRequest['options'][number]): [string, string | null] => {
    const said = pick(value);
    return [pick(name) ?? '', said === 'true' ? t('common.yes') : said === 'false' ? t('common.no') : said];
  };
}

/** When a test print was answered, in a few words; an answer given on the site may have no date here. */
export function useAnswered() {
  const { t } = useTranslation();
  const { data: preferences } = useUiPreferences();
  return (verdict: 'accepted' | 'rejected', at: string | null | undefined) =>
    t(`drukarmyCheck.${verdict}`, { date: formatDateOnly(at, undefined, preferences?.date_format) }).trim();
}

/** The variant in a few words, as it stands beside the product's name: "600, black". */
export function useVariantWords() {
  const optionWords = useOptionWords();
  return (options: DrukArmyRequest['options']): string =>
    options
      .map((option) => {
        const [name, value] = optionWords(option);
        // A bare yes or no says nothing without its question.
        return /^(true|false)$/.test(option.value.uk ?? option.value.en ?? '') ? `${name}: ${value}` : value;
      })
      .filter(Boolean)
      .join(', ');
}

/** How much of a take is taken and shipped. */
export function takenWords({ reserved, shipped }: DrukArmyUnorderedTake, t: TFunction): string {
  const taken = t('drukarmyTake.reserved', { count: reserved });
  return shipped > 0 ? `${taken} · ${t('drukarmyTake.shipped', { count: shipped })}` : taken;
}

/** What to write on a parcel, as PrintArmy's site words it; `code` – its own code of the product, when it is known. */
export function useParcelWords() {
  const { t } = useTranslation();
  return (request: number, code: string | null, count: number) =>
    t('drukarmyShip.parcelWords', { request, code: code ?? '', count }).replace(/ {2,}/g, ' ');
}

/** A value DrukArmy names by a key; one this build does not know is shown as it came. */
export function useLabels() {
  const { t } = useTranslation();
  return useMemo(() => {
    const label = (group: string) => (key: string) =>
      t(`drukarmyRequests.${group}.${key}`, { defaultValue: key.replace(/_/g, ' ') });
    return { color: label('colors'), difficulty: label('difficulties') };
  }, [t]);
}

/** Width × length × height, when all three are known. */
export function useSize() {
  const { t } = useTranslation();
  return ({ width, length, height }: DrukArmyRequest): string | null =>
    width !== null && length !== null && height !== null
      ? t('drukarmyRequests.size', { size: `${width}×${length}×${height}` })
      : null;
}

const MARKUP = {
  ALLOWED_TAGS: ['p', 'div', 'br', 'b', 'strong', 'i', 'em', 'u', 's', 'del', 'a', 'ul', 'ol', 'li', 'blockquote', 'pre', 'h1', 'h2', 'h3', 'h4'],
  ALLOWED_ATTR: ['href'],
  // Kept by default whatever the list says, and `data-hint` is a word of our own.
  ALLOW_DATA_ATTR: false,
  ALLOW_ARIA_ATTR: false,
};

/** DrukArmy's markup made safe to show: words, lists and links, no pictures or styles. Links open
 *  beside BamDude. Null when nothing is left to read. */
export function cleanMarkup(html: string | null): string | null {
  if (!html) return null;
  const body = DOMPurify.sanitize(html, { ...MARKUP, RETURN_DOM: true });
  if (!body?.textContent?.trim()) return null;
  for (const link of body.querySelectorAll('a')) {
    link.setAttribute('target', '_blank');
    link.setAttribute('rel', 'noopener noreferrer');
  }
  return body.innerHTML;
}
