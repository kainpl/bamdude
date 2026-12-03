/**
 * The automatic-calibration review names a direct rack's row as Bambu Studio does (N01 C).
 *
 * `CalibrationWizardSavePage.cpp`: on a rack a result is "<PrintTool> | <diameter> mm <flow>"
 * — the hotend that measured it — not an AMS unit number (32 / 33 would read "AMS 33").
 * Every other printer keeps "AMS n Slot m".
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { CalibrationAutoSavePage } from '../../components/calibration/CalibrationAutoSavePage';
import { api, type CalibrationSessionOut, type ExtrusionCaliResultOut } from '../../api/client';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      k === 'filamentCali.autoSave.rackHotend' ? `${o?.tool} | ${o?.diameter} mm ${o?.flow}` : k,
  }),
}));

function result(over: Partial<ExtrusionCaliResultOut>): ExtrusionCaliResultOut {
  return {
    tray_id: 0,
    ams_id: 0,
    slot_id: 0,
    extruder_id: 0,
    nozzle_diameter: 0.4,
    nozzle_volume_type: 'standard',
    filament_id: 'GFA00',
    setting_id: '',
    k_value: 0.98,
    n_coef: 0,
    confidence: 0,
    nozzle_pos_id: -1,
    nozzle_sn: '',
    ...over,
  };
}

describe('CalibrationAutoSavePage', () => {
  it('"Apply to slot" unticked still saves the result; a failed measurement is not saved', async () => {
    vi.spyOn(api, 'getCalibrationAutoResults').mockResolvedValue([
      result({ tray_id: 0, confidence: 0 }),
      result({ tray_id: 1, slot_id: 1, confidence: 2 }),
    ]);
    const onSubmit = vi.fn(async () => {});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <CalibrationAutoSavePage
          session={{ printer_id: 1, cali_mode: 'auto_pa_line' } as unknown as CalibrationSessionOut}
          onSubmit={onSubmit}
          onDiscard={vi.fn()}
          isSubmitting={false}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByText('filamentCali.autoSave.notSaved')).toBeInTheDocument();
    const applies = screen.getAllByRole('checkbox');
    expect(applies).toHaveLength(1);
    applies[0].click();
    screen.getByText('filamentCali.autoSave.saveSelected').click();
    await vi.waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    const sent = (onSubmit.mock.calls[0] as unknown as [{ results: { tray_id: number; save: boolean; apply: boolean }[] }])[0].results;
    expect(sent.find((r) => r.tray_id === 0)).toMatchObject({ save: true, apply: false });
    expect(sent.find((r) => r.tray_id === 1)).toMatchObject({ save: false });
  });

  it('an empty answer says so and closes without saving, never "Save selected"', async () => {
    vi.spyOn(api, 'getCalibrationAutoResults').mockResolvedValue([]);
    const onSubmit = vi.fn();
    const onDiscard = vi.fn(async () => {});
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <CalibrationAutoSavePage
          session={{ printer_id: 1, cali_mode: 'pa_line' } as unknown as CalibrationSessionOut}
          onSubmit={onSubmit}
          onDiscard={onDiscard}
          isSubmitting={false}
        />
      </QueryClientProvider>,
    );
    expect(await screen.findByText('filamentCali.autoSave.noResult')).toBeInTheDocument();
    expect(screen.queryByText('filamentCali.autoSave.saveSelected')).not.toBeInTheDocument();
    screen.getByText('filamentCali.autoSave.closeWithoutResult').click();
    expect(onDiscard).toHaveBeenCalledTimes(1);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('names a rack row by its PrintTool and hotend, and an AMS row by its slot', async () => {
    vi.spyOn(api, 'getCalibrationAutoResults').mockResolvedValue([
      result({ tray_id: 30, ams_id: 32, slot_id: 2, nozzle_pos_id: 0x12, nozzle_volume_type: 'high_flow' }),
      result({ tray_id: 1, ams_id: 0, slot_id: 1 }),
    ]);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <CalibrationAutoSavePage
          session={{ printer_id: 1, cali_mode: 'flow_rate' } as unknown as CalibrationSessionOut}
          onSubmit={vi.fn()}
          onDiscard={vi.fn()}
          isSubmitting={false}
        />
      </QueryClientProvider>,
    );

    expect(await screen.findByText('3 | 0.4 mm filamentCali.autoSave.flow.high_flow · GFA00')).toBeInTheDocument();
    expect(screen.getByText('AMS 1 Slot 2 · GFA00')).toBeInTheDocument();
    expect(screen.queryByText(/AMS 33/)).not.toBeInTheDocument();
  });
});
