/**
 * The first slot set by hand pins the whole target, so the slots nobody touched
 * keep what the panel showed: the server's plan, never the dialog's own
 * provisional match, which ranks differently (G03 consilium r6, R6-M1).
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

async function pickForSecondSlot(props: { manualMappings: Record<number, number>; resolvedMapping?: number[] }) {
  const onManualMappingChange = vi.fn();
  render(
    <FilamentMapping printerId={1} filamentReqs={filamentReqs} manualMappings={props.manualMappings}
      resolvedMapping={props.resolvedMapping} onManualMappingChange={onManualMappingChange}
      currencySymbol="$" defaultCostPerKg={0} defaultExpanded />,
  );
  await waitFor(() => expect(screen.getAllByRole('button', { name: /slot for/i })).toHaveLength(2));
  fireEvent.click(screen.getAllByRole('button', { name: /slot for/i })[1]);
  fireEvent.click(screen.getByRole('option', { name: /^A1/ }));
  expect(onManualMappingChange).toHaveBeenCalledTimes(1);
  return onManualMappingChange.mock.calls[0][0] as Record<number, number>;
}

describe('FilamentMapping – a hand-set slot keeps the server plan for the rest', () => {
  it('seeds the untouched slots from the plan the server showed', async () => {
    // The server drained the 20 % blue PLA for the red slot (lowest remaining
    // first, above a non-exact colour); the dialog's own match would take the
    // "similar" 80 % red. Setting slot 2 by hand must pin the server's choice.
    expect(await pickForSecondSlot({ manualMappings: {}, resolvedMapping: [3, 1] })).toEqual({ 1: 3, 2: 0 });
  });

  it('keeps slots already set by hand as they are', async () => {
    expect(await pickForSecondSlot({ manualMappings: { 1: 2 }, resolvedMapping: [3, 1] })).toEqual({ 1: 2, 2: 0 });
  });

  it('without an answer from the server it pins only the touched slot, as before', async () => {
    expect(await pickForSecondSlot({ manualMappings: {} })).toEqual({ 2: 0 });
  });

  it('a slot the server left unmapped is not pinned', async () => {
    expect(await pickForSecondSlot({ manualMappings: {}, resolvedMapping: [-1, 1] })).toEqual({ 2: 0 });
  });
});
