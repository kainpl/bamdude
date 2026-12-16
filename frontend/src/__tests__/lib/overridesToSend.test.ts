// @vitest-environment node
/**
 * What a slice is sent of the settings panel's values is worked out when it is
 * read, through the schema of the slicer that slices and against the baseline
 * it slices with – never a copy serialised at the last edit, which a change of
 * preset or of slicer would leave stale.
 */
import { describe, expect, it } from 'vitest';

import orcaSchemaJson from '../../data/slicer/orcaslicer/process-schema.json';
import studioSchemaJson from '../../data/slicer/bambu_studio/process-schema.json';
import { overridesToSend } from '../../lib/slicerSettings';
import type { ProcessSchema } from '../../types/slicerSettings';

const orca = orcaSchemaJson as unknown as ProcessSchema;
const studio = studioSchemaJson as unknown as ProcessSchema;

describe('overridesToSend', () => {
  it("serialises through the slicer's schema", () => {
    expect(overridesToSend({ sparse_infill_density: '35', enable_support: true }, studio)).toEqual({
      sparse_infill_density: '35%',
      enable_support: '1',
    });
  });

  it('sends nothing the baseline already says, and follows a changed baseline', () => {
    const values = { wall_loops: '3' };
    expect(overridesToSend(values, orca, { wall_loops: '2' })).toEqual({ wall_loops: '3' });
    // The preset picked since says 3: the same edit is no override any more.
    expect(overridesToSend(values, orca, { wall_loops: '3' })).toEqual({});
  });

  it('sends a slicer only the options it has, and keeps the rest for a switch back', () => {
    // staggered_inner_seams is OrcaSlicer's; Studio has no such option.
    const values = { staggered_inner_seams: true, wall_loops: '4' };
    expect(studio.staggered_inner_seams).toBeUndefined();
    expect(overridesToSend(values, studio)).toEqual({ wall_loops: '4' });
    expect(overridesToSend(values, orca)).toEqual({ staggered_inner_seams: '1', wall_loops: '4' });
  });
});
