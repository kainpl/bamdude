// @vitest-environment node
/**
 * The settings panel shows the slicer that slices, and the slice is sent the
 * panel's values as that slicer reads them – wiring, read off the source like
 * the other SliceModal checks. What `overridesToSend` keeps and how is tested
 * in `lib/overridesToSend.test.ts`, the panel in `SlicerSettingsPanel.test.tsx`.
 *
 * ⚠️ The serialised copy used to be stored at the panel's last edit, through
 * the schema of the moment: a preset picked since kept an override equal to
 * its own value, and a slicer switched since was sent the other slicer's keys.
 * The panel's values and the file's ticked settings are judged together
 * (`settleSlice`, `lib/slicerValidate.test.ts`): what the slicer does not
 * take, or a combination it refuses holds back, is not sent.
 */
import { describe, expect, it } from 'vitest';

import modalSource from '../../components/SliceModal.tsx?raw';

describe('SliceModal – the process settings it sends', () => {
  it('hands the panel the slicer that slices', () => {
    expect(modalSource).toContain('const panelSlicer = sliceSlicer ?? slicer.forPresets;');
    const panel = modalSource.slice(modalSource.indexOf('<SlicerSettingsPanel'));
    expect(panel.slice(0, panel.indexOf('/>'))).toContain('slicer={panelSlicer}');
  });

  it('tells the panel which slicer each value was set under, and records it on every change', () => {
    const panel = modalSource.slice(modalSource.indexOf('<SlicerSettingsPanel'));
    const props = panel.slice(0, panel.indexOf('/>'));
    expect(props).toContain('onChange={changeProcessOverrides}');
    expect(props).toContain('valuesSetUnder={overridesSetUnder}');
    expect(modalSource).toContain('const changeProcessOverrides = (next: Record<string, SettingValue>, changed?: string) => {');
    expect(modalSource).toContain('setOverridesSetUnder(setUnderAfter(overridesSetUnder, processOverrides, next, panelSlicer, changed));');
    expect(modalSource).toContain('const valueOrigin = useMemo(() => ({ slicer: panelSlicer, setUnder: overridesSetUnder })');
  });

  it("works out the request's overrides when it is sent, through that slicer's schema and the slice's baseline", () => {
    expect(modalSource).toContain('await loadSlicerProcessData(panelSlicer)');
    expect(modalSource).toContain('const sending = data ? settle(data) : null;');
    expect(modalSource).toContain('serializeOverrides(sending.sent, data.schema)');
    expect(modalSource).toContain('process_overrides: processOverridesBody');
    // One judgement for the header, the slots and the request.
    for (const read of ['values: processOverrides,', 'baseline: sliceBaseline,', 'origin: valueOrigin,']) {
      expect(modalSource).toContain(read);
    }
  });

  it('keeps no serialised copy from the last edit', () => {
    expect(modalSource).not.toContain('serializedProcessOverrides');
    expect(modalSource).not.toContain('setSerializedProcessOverrides');
  });

  it("counts in the header what the slice would be sent now, and none while it slices with the file's own settings", () => {
    expect(modalSource).toContain('const processOverridesSent = settled ? Object.keys(settled.sent).length : 0;');
    expect(modalSource).toMatch(/\{useEmbedded\s*\?\s*t\('slice\.processSettingsFromFile'\)/);
  });

  it('counts the slots of what the slice is sent: never a value the slicer does not take, nor one held back', () => {
    // The request leaves out what a refused combination holds back, so the slot count does too.
    expect(modalSource).toMatch(
      /panelData\s*\?\s*Object\.fromEntries\(\s*Object\.entries\(takenValues\(processOverrides, panelData\.schema, valueOrigin\)\)\.filter\(\s*\(\[key\]\) => !settled\?\.held\.has\(key\),?\s*\),?\s*\)\s*:\s*\{\}/,
    );
  });
});
