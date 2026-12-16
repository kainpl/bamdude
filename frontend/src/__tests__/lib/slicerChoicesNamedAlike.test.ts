// @vitest-environment node
/**
 * A choice both slicers have, labelled differently, is either one thing in
 * other words or two things that share a name. The second kind is never sent
 * to a slicer it was not picked under (`NAMED_ALIKE`); every difference in the
 * bundled data is one or the other here, so a new release's new difference
 * fails until somebody reads it and decides.
 */
import { describe, expect, it } from 'vitest';

import orcaSchemaJson from '../../data/slicer/orcaslicer/process-schema.json';
import studioSchemaJson from '../../data/slicer/bambu_studio/process-schema.json';
import { NAMED_ALIKE } from '../../lib/slicerSettings';
import type { ProcessSchema } from '../../types/slicerSettings';

const orca = orcaSchemaJson as unknown as ProcessSchema;
const studio = studioSchemaJson as unknown as ProcessSchema;

/** Read and judged one thing: the labels differ in wording only. */
const SAME_CHOICE_OTHER_WORDS: Record<string, string[]> = {
  fuzzy_skin: ['none'], // "None(allow paint)" / "Painted only": no fuzzy skin but where painted
  ironing_type: ['solid', 'top', 'topmost'],
  support_style: ['default'],
  support_type: ['normal(auto)', 'normal(manual)', 'tree(auto)', 'tree(manual)'],
  timelapse_type: ['0'], // "Instant" / "Traditional": the same tlTraditional
  wall_sequence: ['inner wall/outer wall', 'inner-outer-inner wall', 'outer wall/inner wall'],
};

function labelled(schema: ProcessSchema, key: string): Map<string, string> {
  const option = schema[key];
  return new Map((option.enum_values ?? []).map((v, i) => [v, option.enum_labels?.[i] ?? v]));
}

describe('choices the slicers label differently', () => {
  it('are each read and judged: other words for one thing, or one name for two', () => {
    const differ: Record<string, string[]> = {};
    for (const key of Object.keys(studio).filter((k) => orca[k]?.enum_values && studio[k].enum_values)) {
      const ours = labelled(studio, key);
      const theirs = labelled(orca, key);
      const values = [...ours.keys()].filter((v) => theirs.has(v) && theirs.get(v) !== ours.get(v)).sort();
      if (values.length) differ[key] = values;
    }
    const judged: Record<string, string[]> = { ...SAME_CHOICE_OTHER_WORDS };
    for (const [key, values] of Object.entries(NAMED_ALIKE)) {
      if (studio[key]?.enum_values) judged[key] = [...(judged[key] ?? []), ...values].sort();
    }
    expect(differ).toEqual(judged);
  });

  it("names brim_ears alike for Bambu Studio's painted brim and OrcaSlicer's mouse ears", () => {
    expect(labelled(studio, 'brim_type').get('brim_ears')).toBe('Painted');
    expect(labelled(orca, 'brim_type').get('brim_ears')).toBe('Mouse ear');
  });
});
