/**
 * What the Slice dialog knows of an archive – its model, plates and filaments – is read from the archive's
 * source, so attaching or removing one makes the dialog ask again (upstream #4065).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { QueryClient } from '@tanstack/react-query';
import { render } from '../utils';
import { server } from '../mocks/server';
import { api } from '../../api/client';
import { ArchivesPage } from '../../pages/ArchivesPage';
import { forgetSliceSource } from '../../utils/sliceSourceQueries';

beforeEach(() => {
  localStorage.clear();
  server.use(
    http.get('/api/v1/archives/', () =>
      HttpResponse.json({
        data: [
          {
            id: 12,
            filename: 'Benchy.gcode.3mf',
            file_path: 'archive/1/Benchy.gcode.3mf',
            source_3mf_path: null,
            print_name: 'Benchy',
            printer_id: null,
            status: 'completed',
            created_at: '2026-12-01T09:00:00Z',
            project_id: null,
            project_name: null,
            created_by_id: 1,
            tags: '',
          },
        ],
        meta: { current_page: 1, per_page: 50, total: 1, last_page: 1 },
      }),
    ),
    http.get('/api/v1/printers/', () => HttpResponse.json([])),
    http.get('/api/v1/projects/', () => HttpResponse.json([])),
    http.get('/api/v1/archives/tags', () => HttpResponse.json([])),
  );
});
afterEach(() => vi.restoreAllMocks());

it('forgets one archive only', async () => {
  const client = new QueryClient();
  for (const id of [12, 13]) {
    client.setQueryData(['sliceArchiveCapabilities', id], {});
    client.setQueryData(['slicePlates', 'archive', id], {});
    client.setQueryData(['sliceFilamentReqs', 'archive', id, 1], {});
  }
  forgetSliceSource(client, 12);
  const stale = client.getQueryCache().getAll().filter((q) => q.state.isInvalidated).map((q) => q.queryKey);
  expect(stale).toEqual([
    ['sliceArchiveCapabilities', 12],
    ['slicePlates', 'archive', 12],
    ['sliceFilamentReqs', 'archive', 12, 1],
  ]);
});

describe.each(['grid', 'list'])('ArchivesPage in the %s view', (view) => {
  it('asks again after a source 3MF is attached', async () => {
    localStorage.setItem('archiveViewMode', view);
    vi.spyOn(api, 'uploadSource3mf').mockResolvedValue({ status: 'ok', filename: 'Benchy.3mf' } as never);
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    const click = vi.spyOn(HTMLInputElement.prototype, 'click').mockImplementation(() => {});

    render(<ArchivesPage />);
    const row = await waitFor(() => {
      const found = document.querySelector('[data-archive-id="12"]');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    fireEvent.contextMenu(row.firstElementChild ?? row);
    fireEvent.click(await screen.findByRole('button', { name: 'Upload Source 3MF' }));
    const picker = click.mock.contexts.at(-1) as HTMLInputElement | undefined;
    expect(picker).toBeDefined();
    fireEvent.change(picker!, { target: { files: [new File(['zip'], 'Benchy.3mf')] } });

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['sliceArchiveCapabilities', 12] }));
  });
});
