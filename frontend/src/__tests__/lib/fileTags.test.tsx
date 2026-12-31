/** The mark of a file PrintArmy has withdrawn (spec drukarmy-files §3): the copy stays, and says that it is not current. */
import { afterEach, describe, expect, it } from 'vitest';

import { FileTagBadges } from '../../components/FileTagBadges';
import i18n from '../../i18n';
import { sortTagsForDisplay } from '../../lib/fileTags';
import { getByHint, render } from '../utils';

afterEach(() => i18n.changeLanguage('en'));

describe('a file PrintArmy has withdrawn', () => {
  it.each([
    ['en', 'Not current', 'PrintArmy has withdrawn this file. This is your copy, and BamDude does not delete it'],
    ['uk', 'Неактуальний', 'ДрукАрмія вилучила цей файл. Це ваша копія, BamDude її не видаляє'],
  ])('is marked in %s, with its hint', async (language, label, hint) => {
    await i18n.changeLanguage(language);
    render(<FileTagBadges tags={['drukarmy_withdrawn', 'stl']} />);
    expect(getByHint(hint)).toHaveTextContent(label);
  });

  it('has the mark before everything else the file says of itself', () => {
    expect(sortTagsForDisplay(['stl', 'geometry', 'makerworld', 'drukarmy_withdrawn'])).toEqual([
      'drukarmy_withdrawn', 'makerworld', 'geometry', 'stl',
    ]);
  });
});
