/**
 * The first slot set by hand pins the whole target, so the slots nobody touched
 * keep what the panel showed: the server's plan, never the dialog's own
 * provisional match, which ranks differently (G03 consilium r6, R6-M1). The panel
 * hands its parent the person's own choices and, beside them, the plan it showed;
 * the parent keeps that plan apart (`mappingIntent.handSetSeed`), so undoing the
 * last choice makes the target automatic again (r7, R7-L2).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { FilamentMapping } from '../../components/PrintModal/FilamentMapping';
import type { PrinterStatus } from '../../api/client';

const filamentReqs = {
  filaments: [
    { slot_id: 1, type: 'PLA', color: '#FF0000', used_grams: 10, used_meters: 3 },
    { slot_id: 2, type: 'PETG', color: '#00FF00', used_grams: 10, used_meters: 3 },
  ],
};

const status = {
  id: 1,
  name: 'P1S',
  connected: true,
  state: 'IDLE',
  ams: [
    {
      id: 0,
      tray: [
        { id: 0, tray_type: 'PETG', tray_color: '0000FFFF', tray_info_idx: 'GFG99', tray_sub_brands: 'Generic PETG' },
        { id: 1, tray_type: 'PETG', tray_color: '00FF00FF', tray_info_idx: 'GFG00', tray_sub_brands: 'Bambu PETG' },
        { id: 2, tray_type: 'PLA', tray_color: 'FE0101FF', tray_info_idx: 'GFA00', tray_sub_brands: 'Bambu PLA', remain: 80 },
        { id: 3, tray_type: 'PLA', tray_color: '0000FFFF', tray_info_idx: 'GFA00', tray_sub_brands: 'Bambu PLA', remain: 20 },
      ],
    },
  ],
  vt_tray: [],
  ams_extruder_map: {},
} as unknown as PrinterStatus;

beforeEach(() => {
  server.use(
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json(status)),
    http.get('/api/v1/printers/:id/spool-assignments', () => HttpResponse.json([])),
  );
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

async function pickForSecondSlot(props: {
  manualMappings: Record<number, number>; resolvedMapping?: number[]; option?: RegExp;
}) {
  const onManualMappingChange = vi.fn();
  render(
    <FilamentMapping printerId={1} filamentReqs={filamentReqs} manualMappings={props.manualMappings}
      resolvedMapping={props.resolvedMapping} onManualMappingChange={onManualMappingChange}
      currencySymbol="$" defaultCostPerKg={0} defaultExpanded />,
  );
  await waitFor(() => expect(screen.getAllByRole('button', { name: /slot for/i })).toHaveLength(2));
  fireEvent.click(screen.getAllByRole('button', { name: /slot for/i })[1]);
  fireEvent.click(screen.getByRole('option', { name: props.option ?? /^A1/ }));
  expect(onManualMappingChange).toHaveBeenCalledTimes(1);
  return onManualMappingChange.mock.calls[0] as [Record<number, number>, number[] | null | undefined];
}

describe('FilamentMapping – a hand-set slot keeps the server plan for the rest', () => {
  it('hands over the touched slot and, beside it, the plan the server showed', async () => {
    // The server drained the 20 % blue PLA for the red slot (lowest remaining
    // first, above a non-exact colour); the dialog's own match would take the
    // "similar" 80 % red. The plan travels beside the choice, not as choices.
    expect(await pickForSecondSlot({ manualMappings: {}, resolvedMapping: [3, 1] })).toEqual([{ 2: 0 }, [3, 1]]);
  });

  it('keeps slots already set by hand as they are', async () => {
    expect(await pickForSecondSlot({ manualMappings: { 1: 2 }, resolvedMapping: [3, 1] }))
      .toEqual([{ 1: 2, 2: 0 }, [3, 1]]);
  });

  it('without an answer from the server there is no plan to hand over', async () => {
    expect(await pickForSecondSlot({ manualMappings: {} })).toEqual([{ 2: 0 }, undefined]);
  });

  it('undoing a slot hands over what is left', async () => {
    const [manual] = await pickForSecondSlot({ manualMappings: { 2: 0 }, resolvedMapping: [3, 0], option: /select slot/i });
    expect(manual).toEqual({});
  });
});
