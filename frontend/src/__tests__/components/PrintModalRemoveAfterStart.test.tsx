/**
 * «Remove from the library once it has started printing» in the queue's print dialog (upstream #3880).
 *
 * Opt-in and off by default, for a library file queued here: ticking it sends
 * `cleanup_library_after_dispatch`, which the queue stores as the file's incarnation and acts on once the
 * printer has accepted. Hidden where it would do nothing or is not the user's call: a user who may not delete
 * the file (the File Manager's Delete rule), an external file, a file a Workshop product prints from, the
 * immediate Print, an archive, a group whose answer goes to its other files, and the Direct-Print flow (the
 * printer card's Print), which sets the removal itself. A submit of several requests sends it on the last one.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';

import { render } from '../utils';
import { server } from '../mocks/server';
import { PrintModal } from '../../components/PrintModal';

const printer = { id: 1, name: 'X1 Carbon', model: 'X1C', ip_address: '192.168.1.100', enabled: true, is_active: true };

const libraryFile = (overrides: Record<string, unknown> = {}) => ({
  id: 5,
  filename: 'benchy.gcode.3mf',
  file_type: 'gcode.3mf',
  is_external: false,
  created_by_id: 7,
  folder_id: null,
  project_id: null,
  file_hash: null,
  file_size: 1024,
  thumbnail_path: null,
  sliced_for_model: 'X1C',
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
  ...overrides,
});

// What the dialog was served: a negative answer means something only once the source it decides by has arrived.
let served: string[] = [];

function useFile(overrides: Record<string, unknown> = {}) {
  served = [];
  server.use(
    http.get('/api/v1/printers/', () => HttpResponse.json([printer])),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json({ connected: true, state: 'IDLE', ams: [], vt_tray: [] })),
    http.get('/api/v1/library/files/:id', () => {
      served.push('file');
      return HttpResponse.json(libraryFile(overrides));
    }),
    http.get('/api/v1/library/files/:id/plates', () => HttpResponse.json({ is_multi_plate: false, plates: [] })),
    http.get('/api/v1/library/files/:id/filament-requirements', () =>
      HttpResponse.json({ file_id: 5, filename: 'benchy.gcode.3mf', filaments: [] }),
    ),
    http.get('/api/v1/archives/:id/plates', () => {
      served.push('archive');
      return HttpResponse.json({ is_multi_plate: false, plates: [] });
    }),
    http.get('/api/v1/archives/:id/filament-requirements', () => HttpResponse.json({ filaments: [] })),
  );
}

function captureQueueAdd() {
  const sent: { body: Record<string, unknown> | null; bodies: Record<string, unknown>[] } = { body: null, bodies: [] };
  server.use(
    http.post('/api/v1/queue/', async ({ request }) => {
      sent.body = (await request.json()) as Record<string, unknown>;
      sent.bodies.push(sent.body);
      return HttpResponse.json({ id: sent.bodies.length, status: 'pending', created_item_ids: [sent.bodies.length] });
    }),
  );
  return sent;
}

function openDialog(props: Record<string, unknown> = {}) {
  return render(
    <PrintModal
      mode="add-to-queue"
      libraryFileId={5}
      archiveName="Benchy"
      initialSelectedPrinterIds={[1]}
      onClose={vi.fn()}
      onSuccess={vi.fn()}
      {...props}
    />,
  );
}

const submit = () => document.querySelector('button[type="submit"]') as HTMLButtonElement;
const box = () => screen.queryByTestId('remove-after-start');

/** Waits until the dialog has its source, and the render after it, so a missing box is an answer. */
async function settled(source: 'file' | 'archive' = 'file') {
  await waitFor(() => expect(served).toContain(source));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 100));
  });
}

describe('PrintModal – remove from the library once it has started printing', () => {
  it('is offered unticked, and an add that leaves it so says nothing about a removal', async () => {
    useFile();
    const sent = captureQueueAdd();
    const user = userEvent.setup();
    openDialog();

    expect(await screen.findByTestId('remove-after-start')).not.toBeChecked();
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body).not.toHaveProperty('cleanup_library_after_dispatch');
  });

  it('asks for the removal when ticked', async () => {
    useFile();
    const sent = captureQueueAdd();
    const user = userEvent.setup();
    openDialog();

    await user.click(await screen.findByTestId('remove-after-start'));
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBe(true);
  });

  it('asks the AutoQueue for the removal when ticked', async () => {
    useFile();
    const sent: { body: Record<string, unknown> | null } = { body: null };
    server.use(
      http.post('/api/v1/auto-queue/', async ({ request }) => {
        sent.body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json([{ id: 9 }]);
      }),
    );
    const user = userEvent.setup();
    openDialog({ initialDispatchMode: 'auto', lockDispatchMode: true, initialSelectedPrinterIds: undefined });

    await user.click(await screen.findByTestId('remove-after-start'));
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBe(true);
  });

  it.each([
    ['for a file on external storage', { is_external: true }, {}],
    ['for a file a Workshop product prints from', { products: [{ id: 3, name: 'Bracket' }] }, {}],
    [
      'in a group whose answer goes to its other files',
      {},
      { groupBadge: { current: 1, total: 2, units: 3 }, applyToRest: true, onApplyToRestChange: () => {} },
    ],
    ['in the immediate Print', {}, { mode: 'reprint' }],
    ['in the Direct-Print flow, which removes its upload itself', {}, { cleanupLibraryAfterDispatch: true }],
    ['when queueing an archive', {}, { libraryFileId: undefined, archiveId: 1 }],
  ])('is not offered %s', async (_case, file, props) => {
    useFile(file);
    openDialog(props);

    await settled('archiveId' in props ? 'archive' : 'file');
    expect(box()).toBeNull();
  });

  it('is offered in a group that asks each of its files itself', async () => {
    useFile();
    openDialog({ groupBadge: { current: 1, total: 2, units: 3 }, applyToRest: false, onApplyToRestChange: vi.fn() });

    expect(await screen.findByTestId('remove-after-start')).toBeInTheDocument();
  });

  it('rides on the last request only, when one submit sends several', async () => {
    useFile();
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer, { ...printer, id: 2, name: 'X1 Carbon 2' }])),
    );
    const sent = captureQueueAdd();
    const user = userEvent.setup();
    openDialog({ initialSelectedPrinterIds: [1, 2] });

    await user.click(await screen.findByTestId('remove-after-start'));
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    // The first job could start and remove the file before the second request is sent.
    await waitFor(() => expect(sent.bodies).toHaveLength(2));
    expect(sent.bodies[0]).not.toHaveProperty('cleanup_library_after_dispatch');
    expect(sent.bodies[1].cleanup_library_after_dispatch).toBe(true);
  });

  it("carries the printer card's upload removal to the queue row its «queue instead» writes", async () => {
    useFile();
    server.use(
      http.get('/api/v1/library/files/:id/filament-requirements', () =>
        HttpResponse.json({ file_id: 5, filename: 'benchy.gcode.3mf', filaments: [{ slot_id: 1, type: 'PETG', color: '#000000', used_grams: 10 }] }),
      ),
      http.post('/api/v1/auto-queue/printer-routing-preview', async ({ request }) => {
        const data = (await request.json()) as { targets: { printer_id: number; plate_id: number }[] };
        return HttpResponse.json({
          targets: data.targets.map((target) => ({
            ...target,
            status: 'unknown',
            mapping: null,
            reason: { code: 'variant_mismatch', message: 'Channel 1 needs PETG.' },
          })),
        });
      }),
    );
    const sent = captureQueueAdd();
    const user = userEvent.setup();
    openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true });

    await user.click(await screen.findByTestId('feasibility-override'));
    const confirmation = await screen.findByRole('dialog', { name: /queue it anyway/i });
    await user.click(within(confirmation).getByRole('button', { name: /wait for compatibility/i }));

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBe(true);
  });

  describe('for a user who may delete only their own files', () => {
    beforeEach(() => {
      server.use(
        http.get('/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false })),
        http.get('/api/v1/auth/me', () =>
          HttpResponse.json({
            id: 9,
            username: 'operator',
            role: 'user',
            is_active: true,
            is_admin: false,
            groups: [{ id: 2, name: 'Operators' }],
            permissions: ['printers:read', 'queue:create', 'library:read_all', 'library:delete_own'],
            created_at: '2024-01-01T00:00:00Z',
          }),
        ),
      );
    });
    afterEach(() => server.resetHandlers());

    it("is not offered on someone else's file", async () => {
      useFile({ created_by_id: 7 });
      openDialog();

      await settled();
      expect(box()).toBeNull();
    });

    it('is offered on their own file', async () => {
      useFile({ created_by_id: 9 });
      openDialog();

      expect(await screen.findByTestId('remove-after-start')).toBeInTheDocument();
    });
  });
});
