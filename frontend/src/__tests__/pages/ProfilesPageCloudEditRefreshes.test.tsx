// A Bambu Cloud edit deletes the preset and saves a copy under a new id
// (upstream #3930): after it – refused or not – every list that named the old
// id is read again, the Slice dialog's preset list included.
import { useEffect } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ProfilesPage } from '../../pages/ProfilesPage';
import { server } from '../mocks/server';
import { render, screen, waitFor } from '../utils';

const base = '*/api/v1';
const custom = { setting_id: 'PFUS-edit-1', name: 'My PETG @BBL X1C', type: 'filament', is_custom: true };
const builtin = { setting_id: 'GFSA00', name: 'Bambu PLA Basic @BBL X1C', type: 'filament', is_custom: false };
let queryClient: QueryClient;
let listReads: number;

function CaptureQueryClient() {
  const client = useQueryClient();
  useEffect(() => { queryClient = client; }, [client]);
  return null;
}

beforeEach(() => {
  listReads = 0;
  server.use(
    http.get(`${base}/cloud/status`, () =>
      HttpResponse.json({ is_authenticated: true, email: 'user@example.com', region: 'global' }),
    ),
    http.get(`${base}/printers/`, () => HttpResponse.json([])),
    http.get(`${base}/slicer/printer-models`, () => HttpResponse.json({})),
    http.get(`${base}/settings/ui-preferences`, () => HttpResponse.json({ preferred_slicer: 'bambu_studio' })),
    http.get(`${base}/cloud/settings`, () => {
      listReads += 1;
      return HttpResponse.json({ filament: [custom, builtin], printer: [], process: [] });
    }),
    http.get(`${base}/cloud/settings/:id`, ({ params }) => HttpResponse.json({
      setting_id: params.id,
      name: params.id === custom.setting_id ? custom.name : builtin.name,
      base_id: builtin.setting_id,
      setting: { filament_type: 'PETG' },
    })),
    http.get(`${base}/cloud/fields/filament`, () => HttpResponse.json({ version: '1', fields: [] })),
  );
});

async function saveAnEdit() {
  const user = userEvent.setup();
  render(<><ProfilesPage /><CaptureQueryClient /></>);
  await user.click(await screen.findByText(custom.name));
  const edit = await screen.findByRole('button', { name: 'Edit' });
  await waitFor(() => expect(edit).not.toBeDisabled());
  await user.click(edit);
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
  const before = listReads;
  await user.click(await screen.findByRole('button', { name: 'Save' }));
  return { before, invalidate };
}

const slicerListDropped = (calls: unknown[][]) =>
  calls.some(([filters]) => JSON.stringify((filters as { queryKey?: unknown } | undefined)?.queryKey) === '["slicerPresets"]');

describe('a Bambu Cloud edit renumbers the preset', () => {
  it('reads the lists again after a saved edit', async () => {
    server.use(http.put(`${base}/cloud/settings/${custom.setting_id}`, () =>
      HttpResponse.json({ setting_id: 'PFUS-edit-2', name: custom.name }),
    ));
    const { before, invalidate } = await saveAnEdit();

    await waitFor(() => expect(listReads).toBeGreaterThan(before));
    expect(slicerListDropped(invalidate.mock.calls)).toBe(true);
  });

  it('reads the lists again after a refused edit, which has still deleted the old preset', async () => {
    const refusal = 'Failed to update setting: The name is taken. The previous version was restored.';
    server.use(http.put(`${base}/cloud/settings/${custom.setting_id}`, () =>
      HttpResponse.json({ detail: refusal }, { status: 502 }),
    ));
    const { before, invalidate } = await saveAnEdit();

    expect(await screen.findByText(refusal)).toBeInTheDocument();
    await waitFor(() => expect(listReads).toBeGreaterThan(before));
    expect(slicerListDropped(invalidate.mock.calls)).toBe(true);
  });
});
