// @vitest-environment node
/** What a person has answered about a merge: only that, and what a new answer makes void. */
import { describe, expect, it } from 'vitest';
import { answer, field, newVariants } from '../../../../components/products/merge/mergeAnswers';
import { preview } from './preview';

const shown = preview();

describe('answer', () => {
  it('keeps each kind of answer by its number, beside the others', () => {
    let said = answer({}, shown, 'options', 23, { to: 21 });
    said = answer(said, shown, 'standing', 11, { to: null, name: 'Навчальний' });
    said = answer(said, shown, 'parts', 336, 335);
    said = answer(said, shown, 'parts', 337, null);
    said = answer(said, shown, 'first_only', 339, false);
    expect(said).toEqual({
      options: { 23: { to: 21 } },
      standing: { 11: { to: null, name: 'Навчальний' } },
      parts: { 336: 335, 337: null },
      first_only: { 339: false },
    });
  });

  it('another group forgets what was said of its own variants and of the first in it, nothing else', () => {
    const said = {
      options: { 23: { to: 21 }, 77: { to: 5 } },
      first_as: { 13: { to: 23 }, 14: { to: 78 } },
      standing: { 11: { to: 20 } },
      parts: { 336: 335 },
      first_only: { 339: false },
    };
    expect(answer(said, shown, 'groups', 13, { to: 11 })).toEqual({
      groups: { 13: { to: 11 } },
      options: { 77: { to: 5 } },
      first_as: { 14: { to: 78 } },
      standing: { 11: { to: 20 } },
      parts: { 336: 335 },
      first_only: { 339: false },
    });
  });

  it('the name of a new group is no other group', () => {
    const said = answer({ options: { 23: { to: null, name: '1 кг' } } }, shown, 'groups', 13, { to: null });
    expect(said.options).toEqual({});
    const named = answer({ ...said, options: { 23: { to: null, name: '1 кг' } } }, shown, 'groups', 13, { to: null, name: 'Маса' });
    expect(named).toEqual({ groups: { 13: { to: null, name: 'Маса' } }, options: { 23: { to: null, name: '1 кг' } }, first_as: {} });
  });

  it('changes nothing it was given', () => {
    const said = { options: { 23: { to: 21 } } };
    answer(said, shown, 'groups', 13, { to: 11 });
    expect(said).toEqual({ options: { 23: { to: 21 } } });
  });
});

it('a field is called as the server calls it', () => {
  expect([field('groups', 13), field('options', 23), field('standing', 11), field('first_as', 13), field('parts', 336), field('first_only', 339)]).toEqual(
    ['group:13', 'option:23', 'standing:11', 'first_as:13', 'part:336', 'first_only:339'],
  );
});

describe('newVariants', () => {
  it('a variant that joins a group of the first', () => {
    expect(newVariants(shown)).toEqual(['1000']);
  });

  it('a variant of the first’s own group that all of the second is', () => {
    const answers = { ...shown.answers, options: { 23: { to: 21, name: null } }, standing: { 11: { to: null, name: 'Навчальний' } } };
    expect(newVariants({ ...shown, answers })).toEqual(['Навчальний']);
  });

  it('of a group that comes whole – every one but what the first is', () => {
    const answers = { ...shown.answers, groups: { 13: { to: null, name: 'Variant' } }, first_as: { 13: { to: null, name: '600' } } };
    expect(newVariants({ ...shown, answers })).toEqual(['1000']);
    expect(newVariants({ ...shown, answers: { ...answers, first_as: { 13: { to: 23, name: null } } } })).toEqual([]);
  });
});
