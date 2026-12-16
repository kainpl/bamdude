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
 */
import { describe, expect, it } from 'vitest';

import modalSource from '../../components/SliceModal.tsx?raw';

describe('SliceModal – the process settings it sends', () => {
  it('hands the panel the slicer that slices', () => {
    expect(modalSource).toContain('const panelSlicer = sliceSlicer ?? slicer.forPresets;');
    const panel = modalSource.slice(modalSource.indexOf('<SlicerSettingsPanel'));
    expect(panel.slice(0, panel.indexOf('/>'))).toContain('slicer={panelSlicer}');
  });

  it("works out the request's overrides when it is sent, through that slicer's schema and the slice's baseline", () => {
    expect(modalSource).toContain(
      'overridesToSend(processOverrides, (await loadSlicerProcessData(panelSlicer)).schema, sliceBaseline)',
    );
    expect(modalSource).toContain('process_overrides: processOverridesBody');
  });

  it('keeps no serialised copy from the last edit', () => {
    expect(modalSource).not.toContain('serializedProcessOverrides');
    expect(modalSource).not.toContain('setSerializedProcessOverrides');
  });

  it("counts in the header what the slice would be sent now", () => {
    expect(modalSource).toContain('overridesToSend(processOverrides, panelData.schema, sliceBaseline)');
  });
});
