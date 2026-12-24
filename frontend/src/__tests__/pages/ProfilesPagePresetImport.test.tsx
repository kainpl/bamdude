/**
 * A preset file imported into New Preset keeps the base picked there, and picking a base keeps
 * what was imported (upstream #4001).
 *
 * Preset files carry "inherits": "" (a 3dfilamentprofiles.com export does), which replaced the
 * picked base's name while the dialog went on showing "Inherits from" that base. Picking the
 * base again, the way round it, threw every imported value away.
 */
import { fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it } from 'vitest';

import { ProfilesPage } from '../../pages/ProfilesPage';
import { server } from '../mocks/server';
import { render, screen, waitFor, within } from '../utils';

const base = '*/api/v1';
const BASE = { setting_id: 'GFSA00', name: 'Bambu PLA Basic @BBL X1C', type: 'filament', is_custom: false };
const OTHER = { setting_id: 'GFSG00', name: 'Bambu PETG Basic @BBL X1C', type: 'filament', is_custom: false };
const PROCESS = { setting_id: 'GP004', name: '0.20mm Standard @BBL X1C', type: 'print', is_custom: false };
const PRESET_FILE = {
  type: 'filament',
  name: 'Geeetech PETG Black @X2D',
  inherits: '',
  from: 'User',
  nozzle_temperature: ['235'],
};

let created: Record<string, unknown> | null;

beforeEach(() => {
  created = null;
  server.use(
    http.get(`${base}/cloud/status`, () =>
      HttpResponse.json({ is_authenticated: true, email: 'user@example.com', region: 'global' }),
    ),
    http.get(`${base}/printers/`, () => HttpResponse.json([])),
    http.get(`${base}/slicer/printer-models`, () => HttpResponse.json({})),
    http.get(`${base}/settings/ui-preferences`, () => HttpResponse.json({ preferred_slicer: 'bambu_studio' })),
    http.get(`${base}/cloud/settings`, () =>
      HttpResponse.json({ filament: [BASE, OTHER], printer: [], process: [PROCESS] }),
    ),
    http.get(`${base}/cloud/settings/:id`, ({ params }) =>
      HttpResponse.json({ setting_id: params.id, name: String(params.id), base_id: '', setting: {} }),
    ),
    http.get(`${base}/cloud/fields/:type`, () => HttpResponse.json({ version: '1', fields: [] })),
    http.post(`${base}/cloud/settings`, async ({ request }) => {
      created = (await request.json()) as Record<string, unknown>;
      return HttpResponse.json({ setting_id: 'PFUS-new', name: created.name, references_left_behind: [] });
    }),
  );
});

const dialog = () => screen.getByRole('dialog', { name: 'Create New Preset' });
const baseSelect = () => within(dialog()).getByText('Base Preset').parentElement!.querySelector('select')!;
const editor = () => dialog().querySelector('textarea')!;
const jsonFile = (content: unknown) =>
  new File([typeof content === 'string' ? content : JSON.stringify(content)], 'preset.json', { type: 'application/json' });

async function openNewPreset() {
  const user = userEvent.setup();
  render(<ProfilesPage />);
  await user.click(await screen.findByRole('button', { name: 'New Preset' }));
  await waitFor(() => expect(baseSelect().querySelector('option[value="GFSA00"]')).not.toBeNull());
  return user;
}

const upload = (user: ReturnType<typeof userEvent.setup>, content: unknown) =>
  user.upload(document.getElementById('file-import') as HTMLInputElement, jsonFile(content));

async function create(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByPlaceholderText('My custom preset'), 'My PETG');
  await user.click(within(dialog()).getByRole('button', { name: /^create$/i }));
  await waitFor(() => expect(created).not.toBeNull());
  return created!.setting as Record<string, unknown>;
}

describe('ProfilesPage: a preset file in New Preset', () => {
  it("keeps the picked base over the file's empty parent", async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');

    await upload(user, PRESET_FILE);
    await screen.findByText('Settings imported from file');

    const setting = await create(user);
    expect(setting.inherits).toBe(BASE.name);
    expect(setting.nozzle_temperature).toEqual(['235']);
  });

  it('keeps a parent the file names itself', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');

    await upload(user, { ...PRESET_FILE, inherits: 'Generic PETG @BBL X2D' });
    await screen.findByText('Settings imported from file');

    // The dialog names the parent the preset is saved with, not the picked base.
    expect(within(dialog()).getByText('Generic PETG @BBL X2D')).toBeInTheDocument();
    expect((await create(user)).inherits).toBe('Generic PETG @BBL X2D');
  });

  it("keeps the picked base over a pasted file's empty parent", async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');

    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));
    fireEvent.change(editor(), { target: { value: JSON.stringify(PRESET_FILE) } });

    expect((await create(user)).inherits).toBe(BASE.name);
  });

  // What this window's own Download writes, and the preset details show.
  const WHOLE = {
    name: 'My PETG',
    type: 'filament',
    base_id: 'GFSG00',
    setting: { inherits: OTHER.name, nozzle_temperature: ['235'] },
  };

  it('reads a whole preset pasted into the JSON tab as an uploaded one', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');

    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));
    fireEvent.change(editor(), { target: { value: JSON.stringify(WHOLE) } });

    const setting = await create(user);
    expect(setting.nozzle_temperature).toEqual(['235']);
    expect(setting.inherits).toBe(OTHER.name);
    expect(setting.setting).toBeUndefined();
  });

  it("sends the id of the parent the file names, not the picked base's", async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await upload(user, WHOLE);
    await screen.findByText('Settings imported from file');

    expect((await create(user)).inherits).toBe(OTHER.name);
    expect(created!.base_id).toBe('GFSG00');
  });

  it("keeps the picked base's id for a parent the account does not list", async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await upload(user, { ...PRESET_FILE, inherits: 'Generic PETG @BBL X2D' });
    await screen.findByText('Settings imported from file');

    await create(user);
    expect(created!.base_id).toBe('GFSA00');
  });

  it('keeps the imported values when a base is picked afterwards, and when it is changed', async () => {
    const user = await openNewPreset();

    await upload(user, PRESET_FILE);
    await screen.findByText('Settings imported from file');
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.selectOptions(baseSelect(), 'GFSG00');

    const setting = await create(user);
    expect(setting.nozzle_temperature).toEqual(['235']);
    expect(setting.inherits).toBe(OTHER.name);
  });

  it('a base taken back is no parent for a file, and picked again it is one', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.selectOptions(baseSelect(), '');
    expect(within(dialog()).queryByText('Inherits from', { exact: false })).toBeNull();

    await upload(user, PRESET_FILE);
    await screen.findByText('Settings imported from file');
    await user.selectOptions(baseSelect(), 'GFSA00');

    const setting = await create(user);
    expect(setting.inherits).toBe(BASE.name);
    expect(setting.nozzle_temperature).toEqual(['235']);
  });

  it("a preset of another type does not keep the first type's base", async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.selectOptions(within(dialog()).getByText('Type').parentElement!.querySelector('select')!, 'print');
    await upload(user, { ...PRESET_FILE, type: 'process' });
    await screen.findByText('Settings imported from file');
    expect(within(dialog()).queryByText('Inherits from', { exact: false })).toBeNull();
    await user.selectOptions(baseSelect(), 'GP004');

    expect((await create(user)).inherits).toBe(PROCESS.name);
    expect(created!.type).toBe('print');
  });

  it('shows an uploaded file in the open JSON tab', async () => {
    const user = await openNewPreset();
    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));

    await upload(user, PRESET_FILE);
    await screen.findByText('Settings imported from file');

    expect(editor().value).toContain('"nozzle_temperature"');
  });

  it('a dropped file is read as an uploaded one', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));

    fireEvent.drop(editor(), { dataTransfer: { files: [jsonFile(PRESET_FILE)] } });
    await screen.findByText('Settings imported from file');

    expect(editor().value).toContain('"nozzle_temperature"');
    expect((await create(user)).inherits).toBe(BASE.name);
  });

  it('a file after broken text in the JSON tab can be saved', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));
    fireEvent.change(editor(), { target: { value: '{ "nozzle' } });

    await upload(user, PRESET_FILE);
    await screen.findByText('Settings imported from file');

    expect((await create(user)).nozzle_temperature).toEqual(['235']);
  });

  it('broken text left in the JSON tab does not block Create from another tab', async () => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');
    await user.click(within(dialog()).getByRole('button', { name: 'JSON' }));
    fireEvent.change(editor(), { target: { value: '{ "nozzle' } });
    await user.click(within(dialog()).getByRole('button', { name: 'Common' }));

    expect((await create(user)).inherits).toBe(BASE.name);
  });

  it.each(['[1, 2]', '"text"', 'null', '{ "setting": [1] }', '{ broken'])('refuses %s as a preset file', async (content) => {
    const user = await openNewPreset();
    await user.selectOptions(baseSelect(), 'GFSA00');

    await upload(user, content);
    await screen.findByText(/^Invalid JSON file/);

    expect(Object.keys(await create(user)).sort()).toEqual(['filament_settings_id', 'inherits']);
  });
});
