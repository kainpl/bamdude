// @vitest-environment node
/**
 * What a slice request says about the nozzles (G01·П1 §11): only what a person changed. A flow
 * changed by hand is its name and every other entry null; nothing changed sends no list; a side
 * list goes only when a side is not Auto; a slice with the file's own settings sends neither.
 * The sidecar's version limits the classes offered: none below 3, Standard and High Flow up to 4.
 */
import { describe, expect, it } from 'vitest';

import { flowsOffered, nozzleRequestFields, savedSides } from '../../components/slice-nozzles/nozzleRequest';

describe('nozzleRequestFields', () => {
  it('no change sends no nozzle_volume_type', () => {
    expect(nozzleRequestFields({ changedFlow: [null, null], sides: [0], useEmbedded: false, sidecarVersion: '1.5.0' })).toEqual({});
  });

  it('a changed entry is a name, the rest null', () => {
    expect(
      nozzleRequestFields({ changedFlow: ['High Flow', null], sides: [0], useEmbedded: false, sidecarVersion: '1.5.0' })
        .nozzle_volume_type,
    ).toEqual(['High Flow', null]);
  });

  it('a side that is not Auto sends the whole list', () => {
    expect(nozzleRequestFields({ changedFlow: [], sides: [0, 2], useEmbedded: false, sidecarVersion: '1.5.0' })).toEqual({
      filament_map: [0, 2],
    });
  });

  it('embedded mode sends neither field', () => {
    expect(
      nozzleRequestFields({ changedFlow: ['High Flow', null], sides: [2], useEmbedded: true, sidecarVersion: '1.5.0' }),
    ).toEqual({});
  });

  it('a class the sidecar does not take is not sent', () => {
    expect(
      nozzleRequestFields({ changedFlow: ['TPU High Flow', 'High Flow'], sides: [0], useEmbedded: false, sidecarVersion: '1.4.0' })
        .nozzle_volume_type,
    ).toEqual([null, 'High Flow']);
    expect(
      nozzleRequestFields({ changedFlow: ['High Flow', null], sides: [0], useEmbedded: false, sidecarVersion: '1.2.0' }),
    ).toEqual({});
  });

  it('a side is sent to an older sidecar, which refuses it out loud', () => {
    expect(nozzleRequestFields({ changedFlow: [], sides: [1], useEmbedded: false, sidecarVersion: '1.2.0' })).toEqual({
      filament_map: [1],
    });
  });
});

describe('flowsOffered', () => {
  const all = ['Standard', 'High Flow', 'TPU High Flow', 'E3D High Flow'] as const;

  it('every class from sidecar 1.5.0', () => {
    expect(flowsOffered([...all], '1.5.0')).toEqual([...all]);
  });

  it('only Standard and High Flow on sidecar 1.3.0 and 1.4.0', () => {
    expect(flowsOffered([...all], '1.3.0')).toEqual(['Standard', 'High Flow']);
    expect(flowsOffered([...all], '1.4.0')).toEqual(['Standard', 'High Flow']);
  });

  it('none below 1.3.0 or while the version is not known', () => {
    expect(flowsOffered([...all], '1.2.0')).toEqual([]);
    expect(flowsOffered([...all], null)).toEqual([]);
    expect(flowsOffered([...all], undefined)).toEqual([]);
  });
});

describe('savedSides', () => {
  it('saves the sides, and none when every one is Auto', () => {
    expect(savedSides([1, 0, 2])).toEqual([1, 0, 2]);
    expect(savedSides([0, 0])).toBeNull();
    expect(savedSides([])).toBeNull();
  });
});
