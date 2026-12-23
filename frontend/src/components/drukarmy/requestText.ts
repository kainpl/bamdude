import { useCallback, useMemo } from 'react';
import DOMPurify from 'dompurify';
import { useTranslation } from 'react-i18next';

import type { DrukArmyRequest, DrukArmyText } from '../../api/client';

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

/** The reader's language of a DrukArmy text, or the other one when there is no translation. */
export function usePick() {
  const { i18n } = useTranslation();
  const ukrainian = i18n.language.startsWith('uk');
  return useCallback(
    (text: DrukArmyText): string | null => (ukrainian ? text.uk ?? text.en : text.en ?? text.uk),
    [ukrainian],
  );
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
