/**
 * A K link stored for a spool but made for another filament is shown and can
 * be removed (upstream #3857). The picker used to list only the calibrations
 * matching the spool's filament, so such a link was hidden — and, still in the
 * selection, saved back on every edit without anyone seeing it.
 */

import { describe, it, expect, vi } from 'vitest';
import { fireEvent, screen } from '@testing-library/react';
import { render } from '../utils';
import { PAProfileSection } from '../../components/spool-form/PAProfileSection';
import { calibrationSelectionKey } from '../../components/spool-form/utils';
import { defaultFormData } from '../../components/spool-form/types';
import type { CalibrationProfile, PrinterWithCalibrations } from '../../components/spool-form/types';

const matching = { cali_idx: 10, filament_id: 'GFN05', setting_id: '', name: 'PAHT-CF', k_value: 0.042, n_coef: 0, extruder_id: 0, nozzle_diameter: '0.4' };
const storedOther = { cali_idx: 20, filament_id: 'GFA00', setting_id: '', name: 'PLA Basic', k_value: 0.02, n_coef: 0, extruder_id: 0, nozzle_diameter: '0.4' };
const unstoredOther = { cali_idx: 21, filament_id: 'GFB00', setting_id: '', name: 'ABS', k_value: 0.03, n_coef: 0, extruder_id: 0, nozzle_diameter: '0.4' };

const printers = [
  { printer: { id: 1, name: 'X1C', connected: true }, calibrations: [matching, storedOther, unstoredOther] },
] as unknown as PrinterWithCalibrations[];

const storedKey = calibrationSelectionKey(1, storedOther as unknown as CalibrationProfile);

function renderSection(setSelectedProfiles = vi.fn()) {
  render(
    <PAProfileSection
      formData={{ ...defaultFormData, material: 'PAHT-CF', slicer_filament: 'GFN05' }}
      updateField={vi.fn()}
      printersWithCalibrations={printers}
      selectedProfiles={new Set([storedKey])}
      setSelectedProfiles={setSelectedProfiles}
      expandedPrinters={new Set(['1'])}
      setExpandedPrinters={vi.fn()}
    />,
  );
  return setSelectedProfiles;
}

describe('PAProfileSection: a stored link for another filament', () => {
  it('lists the stored link, marked, beside the matching profile', () => {
    renderSection();

    expect(screen.getByText('PAHT-CF')).toBeInTheDocument();
    expect(screen.getByText('PLA Basic')).toBeInTheDocument();
    expect(screen.getByText('Other filament')).toBeInTheDocument();
    // Only the stored one: another filament's profile nobody linked stays out.
    expect(screen.queryByText('ABS')).not.toBeInTheDocument();
  });

  it('unchecking it removes the link from the selection', () => {
    const setSelectedProfiles = renderSection();

    const row = screen.getByText('PLA Basic').closest('label')!;
    fireEvent.click(row.querySelector('input[type="checkbox"]')!);

    const update = setSelectedProfiles.mock.calls[0][0] as (prev: Set<string>) => Set<string>;
    expect(update(new Set([storedKey])).has(storedKey)).toBe(false);
  });
});
