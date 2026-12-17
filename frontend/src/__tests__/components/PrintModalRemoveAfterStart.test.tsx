/**
 * «Remove from the library once it has started printing» in the queue's print dialog (upstream #3880).
 *
 * Opt-in and off by default, for a library file queued here: ticking it sends
 * `cleanup_library_after_dispatch`, which the queue stores as the file's incarnation and acts on once the
 * printer has accepted. Hidden where it would do nothing or is not the user's call: a user who may not delete
 * the file (the File Manager's Delete rule), an external file, a file a Workshop product prints from, the
 * immediate Print, an archive, a group whose answer goes to its other files, a dialog the same run asks about the
 * file again, and the Direct-Print flow (the printer card's Print), which sets the removal itself -- for a file
 * the box could be offered for. A submit of several requests sends it on the last one, and says what a partial
 * outcome did to it.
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
      { groupBadge: { current: 1, total: 2, units: 3, members: 3 }, applyToRest: true, onApplyToRestChange: () => {} },
    ],
    ['where a later dialog of the same run asks about this file again', {}, { fileAskedAgainLater: true }],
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
    openDialog({ groupBadge: { current: 1, total: 2, units: 3, members: 3 }, applyToRest: false, onApplyToRestChange: vi.fn() });

    expect(await screen.findByTestId('remove-after-start')).toBeInTheDocument();
  });

  it('is offered for one file of several plates, whose group answers no other file', async () => {
    useFile();
    openDialog({ groupBadge: { current: 1, total: 1, units: 3, members: 1 }, applyToRest: true, onApplyToRestChange: vi.fn() });

    expect(await screen.findByTestId('remove-after-start')).toBeInTheDocument();
    expect(screen.queryByRole('checkbox', { name: /apply to the rest/i })).toBeNull();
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

  it('rides on the last block only under Run next', async () => {
    useFile();
    const blocks: Record<string, unknown>[][] = [];
    server.use(
      http.get('/api/v1/printers/', () => HttpResponse.json([printer, { ...printer, id: 2, name: 'X1 Carbon 2' }])),
      http.post('/api/v1/queue/next-block', async ({ request }) => {
        const { items } = (await request.json()) as { items: Record<string, unknown>[] };
        blocks.push(items);
        return HttpResponse.json(items.map((_item, i) => ({ id: blocks.length * 10 + i, status: 'pending' })));
      }),
    );
    const user = userEvent.setup();
    openDialog({ initialSelectedPrinterIds: [1, 2] });

    await user.click(await screen.findByTestId('remove-after-start'));
    await user.click(await screen.findByLabelText('Run next'));
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(blocks).toHaveLength(2));
    expect(blocks[0][0]).not.toHaveProperty('cleanup_library_after_dispatch');
    expect(blocks[1][0].cleanup_library_after_dispatch).toBe(true);
  });

  describe('when one submit lands only in part', () => {
    function useTwoPrinters(refused: number) {
      useFile();
      const sent: Record<string, unknown>[] = [];
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([printer, { ...printer, id: 2, name: 'X1 Carbon 2' }])),
        http.post('/api/v1/queue/', async ({ request }) => {
          const body = (await request.json()) as Record<string, unknown>;
          sent.push(body);
          if (body.queue_id === refused) return HttpResponse.json({ detail: 'The queue is paused' }, { status: 409 });
          return HttpResponse.json({ id: sent.length, status: 'pending', created_item_ids: [sent.length] });
        }),
      );
      return sent;
    }

    it('says the file stays when the request that asked for its removal was refused', async () => {
      const sent = useTwoPrinters(2);
      const user = userEvent.setup();
      openDialog({ initialSelectedPrinterIds: [1, 2] });

      await user.click(await screen.findByTestId('remove-after-start'));
      await waitFor(() => expect(submit()).toBeEnabled());
      await user.click(submit());

      await waitFor(() => expect(sent).toHaveLength(2));
      expect(await screen.findByText(/The file stays in the library/)).toBeInTheDocument();
      // The dialog stays for the refused printer, still asking for the removal: a retry carries it.
      expect(box()).toBeChecked();
    });

    it('unticks the box once the request that asked for the removal landed, so a retry does not ask again', async () => {
      const sent = useTwoPrinters(1);
      const user = userEvent.setup();
      openDialog({ initialSelectedPrinterIds: [1, 2] });

      await user.click(await screen.findByTestId('remove-after-start'));
      await waitFor(() => expect(submit()).toBeEnabled());
      await user.click(submit());

      await waitFor(() => expect(sent).toHaveLength(2));
      expect(sent[1].cleanup_library_after_dispatch).toBe(true);
      await waitFor(() => expect(box()).not.toBeChecked());
      expect(screen.queryByText(/The file stays in the library/)).toBeNull();
      expect(await screen.findByText(/The file leaves the library once the job that asked for its removal starts/)).toBeInTheDocument();
    });

    function useTwoPrintersNext(refused: number) {
      useFile();
      const blocks: Record<string, unknown>[][] = [];
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([printer, { ...printer, id: 2, name: 'X1 Carbon 2' }])),
        http.post('/api/v1/queue/next-block', async ({ request }) => {
          const { items } = (await request.json()) as { items: Record<string, unknown>[] };
          blocks.push(items);
          if (items[0].queue_id === refused) return HttpResponse.json({ detail: 'The queue is paused' }, { status: 409 });
          return HttpResponse.json(items.map((_item, i) => ({ id: blocks.length * 10 + i, status: 'pending' })));
        }),
      );
      return blocks;
    }

    it.each([
      [2, /The file stays in the library/, true],
      [1, /The file leaves the library once the job that asked for its removal starts/, false],
    ])('under Run next, with printer %s refused, says what became of the removal', async (refused, sentence, stillTicked) => {
      const blocks = useTwoPrintersNext(refused);
      const user = userEvent.setup();
      openDialog({ initialSelectedPrinterIds: [1, 2] });

      await user.click(await screen.findByTestId('remove-after-start'));
      await user.click(await screen.findByLabelText('Run next'));
      await waitFor(() => expect(submit()).toBeEnabled());
      await user.click(submit());

      await waitFor(() => expect(blocks).toHaveLength(2));
      expect(blocks[1][0].cleanup_library_after_dispatch).toBe(true);
      expect(await screen.findByText(sentence)).toBeInTheDocument();
      if (stillTicked) expect(box()).toBeChecked();
      else await waitFor(() => expect(box()).not.toBeChecked());
    });
  });

  describe("the printer card's Print with two printers", () => {
    function useTwoPrinterPrints(refused: number | null) {
      useFile();
      const sent: { printer: number; body: Record<string, unknown> }[] = [];
      server.use(
        http.get('/api/v1/printers/', () => HttpResponse.json([printer, { ...printer, id: 2, name: 'X1 Carbon 2' }])),
        http.post('/api/v1/library/files/:id/print', async ({ request }) => {
          const printerId = Number(new URL(request.url).searchParams.get('printer_id'));
          const body = (await request.json()) as Record<string, unknown>;
          sent.push({ printer: printerId, body });
          if (printerId === refused) return HttpResponse.json({ detail: 'The printer is busy' }, { status: 409 });
          return HttpResponse.json({ status: 'started', archive_id: sent.length });
        }),
      );
      return sent;
    }

    it('asks for the removal on the last print only', async () => {
      const sent = useTwoPrinterPrints(null);
      const user = userEvent.setup();
      openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true, initialSelectedPrinterIds: [1, 2] });

      await settled();
      await waitFor(() => expect(submit()).toBeEnabled());
      await user.click(submit());

      await waitFor(() => expect(sent).toHaveLength(2));
      expect(sent[0].body.cleanup_library_after_dispatch).toBeUndefined();
      expect(sent[1].body.cleanup_library_after_dispatch).toBe(true);
    });

    it.each([
      [2, /The file stays in the library/],
      [1, /The file leaves the library once the job that asked for its removal starts/],
    ])('with printer %s refused, says what became of the removal', async (refused, sentence) => {
      const sent = useTwoPrinterPrints(refused);
      const user = userEvent.setup();
      openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true, initialSelectedPrinterIds: [1, 2] });

      await settled();
      await waitFor(() => expect(submit()).toBeEnabled());
      await user.click(submit());

      await waitFor(() => expect(sent).toHaveLength(2));
      expect(await screen.findByText(sentence)).toBeInTheDocument();
    });
  });

  it.each([
    ['for a file a Workshop product prints from', { products: [{ id: 3, name: 'Bracket' }] }, undefined],
    ['for a file on external storage', { is_external: true }, undefined],
    ['for a file of its own upload', {}, true],
  ])("lets the printer card's Print ask for the removal only %s", async (_case, file, expected) => {
    useFile(file);
    const sent: { body: Record<string, unknown> | null } = { body: null };
    server.use(
      http.post('/api/v1/library/files/:id/print', async ({ request }) => {
        sent.body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ status: 'started', archive_id: 1 });
      }),
    );
    const user = userEvent.setup();
    openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true });

    await settled();
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBe(expected);
  });

  it("lets the printer card's Print through without the removal when the file's details fail", async () => {
    useFile();
    server.use(
      http.get('/api/v1/library/files/:id', () => {
        served.push('file');
        return HttpResponse.json({ detail: 'Internal error' }, { status: 500 });
      }),
    );
    const sent: { body: Record<string, unknown> | null } = { body: null };
    server.use(
      http.post('/api/v1/library/files/:id/print', async ({ request }) => {
        sent.body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ status: 'started', archive_id: 1 });
      }),
    );
    const user = userEvent.setup();
    openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true });

    await settled();
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBeUndefined();
  });

  it("holds the printer card's Print until the file's details have answered", async () => {
    useFile();
    let release: () => void = () => {};
    const answered = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.get('/api/v1/library/files/:id', async () => {
        await answered;
        served.push('file');
        return HttpResponse.json(libraryFile());
      }),
    );
    const sent: { body: Record<string, unknown> | null } = { body: null };
    server.use(
      http.post('/api/v1/library/files/:id/print', async ({ request }) => {
        sent.body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ status: 'started', archive_id: 1 });
      }),
    );
    const user = userEvent.setup();
    openDialog({ mode: 'reprint', cleanupLibraryAfterDispatch: true });

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 300));
    });
    expect(submit()).toBeDisabled();

    release();
    await settled();
    await waitFor(() => expect(submit()).toBeEnabled());
    await user.click(submit());

    await waitFor(() => expect(sent.body).not.toBeNull());
    expect(sent.body?.cleanup_library_after_dispatch).toBe(true);
  });

  it.each([
    ['of its own upload', {}, true],
    ['never for a file a Workshop product prints from', { products: [{ id: 3, name: 'Bracket' }] }, undefined],
    ['never for a file on external storage', { is_external: true }, undefined],
  ])("carries the printer card's upload removal to the queue row its «queue instead» writes %s", async (_case, file, expected) => {
    useFile(file);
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
    expect(sent.body?.cleanup_library_after_dispatch).toBe(expected);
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
