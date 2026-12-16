// BamDude saves a Bambu Cloud edit by deleting the preset and posting a copy under a
// new id (upstream #3930): after it – refused or not – every list that named the old
// id is read again, the Slice dialog's lists included; a refused edit leaves the editor
// on the preset that exists now, so its next Save does not name the deleted one.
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
const RESTORED = 'PFUS-back-3';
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

async function openPreset() {
  const user = userEvent.setup();
  render(<><ProfilesPage /><CaptureQueryClient /></>);
  await user.click(await screen.findByText(custom.name));
  return user;
}

async function saveAnEdit() {
  const user = await openPreset();
  const edit = await screen.findByRole('button', { name: 'Edit' });
  await waitFor(() => expect(edit).not.toBeDisabled());
  await user.click(edit);
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
  const before = listReads;
  await user.click(await screen.findByRole('button', { name: 'Save' }));
  return { user, before, invalidate };
}

const EVERY_LIST = ['cloudSettings', 'slicerPresets', 'slicer-pipelines', 'filamentPresets', 'slicerLoadedFilaments'];

const dropped = (calls: unknown[][]) =>
  calls.map(([filters]) => (filters as { queryKey?: unknown[] } | undefined)?.queryKey?.[0]);

const refusedEdit = (restored: string | null, left: string[] = []) =>
  HttpResponse.json(
    {
      detail: {
        error: 'cloud_edit_refused',
        message: `Failed to update setting: The name is taken. The previous version ${restored ? 'was restored' : 'could not be restored'}.`,
        restored_setting_id: restored,
        references_left_behind: left,
      },
    },
    { status: 502 },
  );

describe('a Bambu Cloud edit renumbers the preset', () => {
  it('reads every list that may name the old id again after a saved edit', async () => {
    server.use(http.put(`${base}/cloud/settings/${custom.setting_id}`, () =>
      HttpResponse.json({ setting_id: 'PFUS-edit-2', name: custom.name, references_left_behind: [] }),
    ));
    const { before, invalidate } = await saveAnEdit();

    await waitFor(() => expect(listReads).toBeGreaterThan(before));
    expect(dropped(invalidate.mock.calls)).toEqual(expect.arrayContaining(EVERY_LIST));
  });

  it('says what still names the old version', async () => {
    server.use(http.put(`${base}/cloud/settings/${custom.setting_id}`, () =>
      HttpResponse.json({ setting_id: 'PFUS-edit-2', name: custom.name, references_left_behind: ['spoolman'] }),
    ));
    await saveAnEdit();

    expect(await screen.findByText(/Spoolman could not be updated/)).toBeInTheDocument();
  });

  it('after a refused edit, reads the lists again and saves the next edit onto the restored preset', async () => {
    const puts: string[] = [];
    server.use(http.put(`${base}/cloud/settings/:id`, ({ params }) => {
      puts.push(String(params.id));
      return puts.length === 1
        ? refusedEdit(RESTORED, ['database'])
        : HttpResponse.json({ setting_id: 'PFUS-edit-4', name: custom.name, references_left_behind: [] });
    }));
    const { user, before, invalidate } = await saveAnEdit();

    expect(await screen.findByText(/The previous version was restored\./)).toBeInTheDocument();
    expect(await screen.findByText(/still name this preset's previous version/)).toBeInTheDocument();
    await waitFor(() => expect(listReads).toBeGreaterThan(before));
    expect(dropped(invalidate.mock.calls)).toEqual(expect.arrayContaining(EVERY_LIST));

    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => expect(puts).toEqual([custom.setting_id, RESTORED]));
  });

  it('after a refused edit that lost the preset, Create saves it again', async () => {
    const posted: unknown[] = [];
    server.use(
      http.put(`${base}/cloud/settings/:id`, () => refusedEdit(null)),
      http.post(`${base}/cloud/settings`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ setting_id: 'PFUS-new-5', name: custom.name });
      }),
    );
    const { user, invalidate } = await saveAnEdit();

    const create = await screen.findByRole('button', { name: 'Create' });
    invalidate.mockClear();
    await user.click(create);

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ type: 'filament', name: custom.name });
    await waitFor(() => expect(dropped(invalidate.mock.calls)).toEqual(expect.arrayContaining(EVERY_LIST)));
  });

  it('reads every list again after a delete', async () => {
    server.use(http.delete(`${base}/cloud/settings/${custom.setting_id}`, () =>
      HttpResponse.json({ success: true, message: 'Setting deleted' }),
    ));
    const user = await openPreset();
    await user.click(await screen.findByRole('button', { name: 'Delete' }));
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');
    await user.click(await screen.findByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(dropped(invalidate.mock.calls)).toEqual(expect.arrayContaining(EVERY_LIST)));
  });
});
