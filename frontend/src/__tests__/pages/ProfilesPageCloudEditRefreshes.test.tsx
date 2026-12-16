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
import { fireEvent, render, screen, waitFor, within } from '../utils';

const base = '*/api/v1';
const custom = { setting_id: 'PFUS-edit-1', name: 'My PETG @BBL X1C', type: 'filament', is_custom: true };
const builtin = { setting_id: 'GFSA00', name: 'Bambu PLA Basic @BBL X1C', type: 'filament', is_custom: false };
const RESTORED = 'PFUS-back-3';
const LOST_TOKEN = 'proof-of-the-lost-preset';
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

// What the person typed into the editor before saving.
const EDITED = { filament_type: 'PETG', nozzle_temperature: ['255'] };

async function typeIntoTheEditor(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: 'JSON' }));
  const json = await screen.findByDisplayValue(/"filament_type": "PETG"/);
  fireEvent.change(json, { target: { value: JSON.stringify(EDITED) } });
}

async function saveAnEdit({ typed = false } = {}) {
  const user = await openPreset();
  const edit = await screen.findByRole('button', { name: 'Edit' });
  await waitFor(() => expect(edit).not.toBeDisabled());
  await user.click(edit);
  if (typed) await typeIntoTheEditor(user);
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
        lost_token: restored ? null : LOST_TOKEN,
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

    expect(await screen.findByText(/Spoolman spools may still name this preset's previous version/)).toBeInTheDocument();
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

  it('after a refused edit that lost the preset, Create saves what the editor holds', async () => {
    const posted: unknown[] = [];
    server.use(
      http.put(`${base}/cloud/settings/:id`, () => refusedEdit(null, ['database_lost', 'spoolman_lost'])),
      http.post(`${base}/cloud/settings`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ setting_id: 'PFUS-new-5', name: custom.name, references_left_behind: ['spoolman'] });
      }),
    );
    const { user, invalidate } = await saveAnEdit({ typed: true });

    const create = await screen.findByRole('button', { name: 'Create' });
    // What still names the lost preset is said for this door: Create moves it.
    expect(await screen.findByText(/pushed presets still name the preset that was lost – Create saves it again/)).toBeInTheDocument();
    expect(await screen.findByText(/Spoolman spools may still name the preset that was lost/)).toBeInTheDocument();
    // It is created again as the type and base it was.
    expect(screen.getByDisplayValue('Filament preset')).toBeDisabled();
    expect(screen.getByDisplayValue(builtin.name)).toBeDisabled();
    invalidate.mockClear();
    await user.click(create);

    await waitFor(() => expect(posted).toHaveLength(1));
    // The preset itself and the edit, not a bare child of the base: the editor was the last
    // place that held it.
    // It hands back the refusal's token, so what named the lost id follows the new preset; what could not is said.
    expect(posted[0]).toMatchObject({
      type: 'filament', name: custom.name, base_id: builtin.setting_id, setting: EDITED, replaces_token: LOST_TOKEN,
    });
    await waitFor(() => expect(dropped(invalidate.mock.calls)).toEqual(expect.arrayContaining(EVERY_LIST)));
    expect(await screen.findByText(/Spoolman spools may still name this preset's previous version/)).toBeInTheDocument();
    // The token proved the loss, so nothing is said to have stayed behind that moved.
    expect(screen.queryByText(/Nothing was moved to this preset/)).not.toBeInTheDocument();
  });

  it('a lost root preset is created again with no base', async () => {
    const posted: unknown[] = [];
    server.use(
      http.get(`${base}/cloud/settings/:id`, ({ params }) => HttpResponse.json({
        setting_id: params.id, name: custom.name, base_id: '', setting: { filament_type: 'PETG' },
      })),
      http.put(`${base}/cloud/settings/:id`, () => refusedEdit(null)),
      http.post(`${base}/cloud/settings`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ setting_id: 'PFUS-new-7', name: custom.name, references_left_behind: [] });
      }),
    );
    const { user } = await saveAnEdit();

    const create = await screen.findByRole('button', { name: 'Create' });
    await waitFor(() => expect(create).not.toBeDisabled());
    await user.click(create);

    await waitFor(() => expect(posted).toHaveLength(1));
    // Never a child of a preset it was not: a root preset has no base.
    expect(posted[0]).toMatchObject({ base_id: '', replaces_token: LOST_TOKEN });
  });

  it('Type and Base stay as the preset was read while it is edited', async () => {
    const user = await openPreset();
    const edit = await screen.findByRole('button', { name: 'Edit' });
    await waitFor(() => expect(edit).not.toBeDisabled());
    await user.click(edit);

    // A Save never sends them, and a lost preset's Create posts them: they cannot drift.
    expect(await screen.findByDisplayValue('Filament preset')).toBeDisabled();
    expect(screen.getByDisplayValue(builtin.name)).toBeDisabled();
  });

  it('a lost preset whose refusal carried no token is created and told that nothing moved', async () => {
    const posted: unknown[] = [];
    server.use(
      http.put(`${base}/cloud/settings/:id`, () =>
        HttpResponse.json(
          {
            detail: {
              error: 'cloud_edit_refused',
              message: 'Failed to update setting: The name is taken. The previous version could not be restored.',
              restored_setting_id: null,
              lost_token: null,
              references_left_behind: ['database_lost'],
            },
          },
          { status: 502 },
        )),
      http.post(`${base}/cloud/settings`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ setting_id: 'PFUS-new-8', name: custom.name, references_left_behind: [] });
      }),
    );
    const { user } = await saveAnEdit();

    const create = await screen.findByRole('button', { name: 'Create' });
    await waitFor(() => expect(create).not.toBeDisabled());
    await user.click(create);

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).not.toHaveProperty('replaces_token');
    expect(await screen.findByText(/Nothing was moved to this preset/)).toBeInTheDocument();
  });

  it('a duplicate starts from the copied preset\'s values', async () => {
    const posted: unknown[] = [];
    server.use(http.post(`${base}/cloud/settings`, async ({ request }) => {
      posted.push(await request.json());
      return HttpResponse.json({ setting_id: 'PFUS-copy-6', name: custom.name });
    }));
    const user = await openPreset();
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Duplicate' }));

    const editor = await screen.findByRole('dialog', { name: 'Duplicate Preset' });
    // A copy is a new preset: its type and base may still be chosen.
    expect(within(editor).getByDisplayValue('Filament preset')).toBeEnabled();
    expect(within(editor).getByDisplayValue(builtin.name)).toBeEnabled();
    await user.click(within(editor).getByRole('button', { name: 'Duplicate' }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ setting: { filament_type: 'PETG' } });
    expect(posted[0]).not.toHaveProperty('replaces_token');  // a copy replaces nothing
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
