/**
 * The authored-families management block: push per cloud, and the Orca
 * conflict dialog with the two explicit answers (overwrite cloud / adopt).
 */

import { useEffect } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { describe, it, expect, beforeEach, vi } from 'vitest';
import { screen, waitFor, fireEvent } from '@testing-library/react';
import { render } from '../utils';
import { AuthoredFamiliesSection } from '../../components/AuthoredFamiliesSection';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const family = {
  filament_id: 'Pabc1234',
  alias: 'Poly PETG B',
  vendor: 'Poly',
  filament_type: 'PETG',
  presets: [
    {
      row_id: 7,
      name: 'Poly PETG B @P1S',
      bambu_pushed_id: null,
      bambu_dirty: false,
      orca_profile_id: 'uuid-1',
      orca_dirty: true,
    },
  ],
};

let resolveCalls: Array<{ preset_row_id: number; action: string }>;

beforeEach(() => {
  resolveCalls = [];
  server.use(
    http.get('/api/v1/filament-families/authored', () => HttpResponse.json({ families: [family] })),
    http.get('/api/v1/filament-families/authoring-options', () =>
      HttpResponse.json({ filament_types: ['PETG'], printer_names: [], push: { bambu: true, orca: true } }),
    ),
    http.get('/api/v1/cloud/status', () => HttpResponse.json({ is_authenticated: false })),
    http.get('/api/v1/orca-cloud/status', () =>
      HttpResponse.json({ connected: true, email: null, user_id: 'u', scope: 'external_app:connect sync:write' }),
    ),
    http.post('/api/v1/filament-families/:id/push', () =>
      HttpResponse.json({
        results: [
          {
            name: 'Poly PETG B @P1S',
            status: 'conflict',
            profile_id: 'uuid-1',
            row_id: 7,
            server_updated_time: 999,
            detail: null,
          },
        ],
      }),
    ),
    http.post('/api/v1/filament-families/:id/push-resolve', async ({ request }) => {
      resolveCalls.push((await request.json()) as { preset_row_id: number; action: string });
      return HttpResponse.json({ status: 'overwritten', profile_id: 'uuid-1' });
    }),
  );
});

let queryClient: QueryClient;

function CaptureQueryClient() {
  const client = useQueryClient();
  useEffect(() => { queryClient = client; }, [client]);
  return null;
}

describe('AuthoredFamiliesSection', () => {
  it('a conflicted push opens the dialog and force resolves it', async () => {
    render(<AuthoredFamiliesSection />);
    await waitFor(() => expect(screen.getByText('Poly PETG B')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: /Orca/ }));
    await waitFor(() => expect(screen.getByTestId('push-conflict-row')).toBeInTheDocument());

    fireEvent.click(screen.getByRole('button', { name: 'Overwrite cloud copy' }));
    await waitFor(() => expect(resolveCalls).toEqual([{ preset_row_id: 7, action: 'force' }]));
    await waitFor(() => expect(screen.queryByTestId('push-conflict-row')).not.toBeInTheDocument());
  });

  it('the bambu button stays disabled while Bambu Cloud is disconnected', async () => {
    render(<AuthoredFamiliesSection />);
    await waitFor(() => expect(screen.getByText('Poly PETG B')).toBeInTheDocument());
    expect(screen.getByRole('button', { name: /Bambu/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Orca/ })).toBeEnabled();
  });

  it('a Bambu push that renumbers a copy reads the cloud lists again and says what stayed behind', async () => {
    // BamDude saves a pushed copy's update as a new copy under a new id (upstream #3930).
    server.use(
      http.get('/api/v1/cloud/status', () => HttpResponse.json({ is_authenticated: true })),
      http.post('/api/v1/filament-families/:id/push', () =>
        HttpResponse.json({
          results: [
            {
              name: 'Poly PETG B @P1S',
              status: 'updated',
              setting_id: 'PFUSnew',
              detail: null,
              references_left_behind: ['spoolman'],
            },
          ],
        }),
      ),
    );
    render(<><AuthoredFamiliesSection /><CaptureQueryClient /></>);
    const bambu = await screen.findByRole('button', { name: /Bambu/ });
    await waitFor(() => expect(bambu).toBeEnabled());
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    fireEvent.click(bambu);

    expect(await screen.findByText(/Spoolman spools may still name this preset's previous version/)).toBeInTheDocument();
    const keys = invalidate.mock.calls.map(([filters]) => (filters as { queryKey?: unknown[] }).queryKey?.[0]);
    expect(keys).toEqual(
      expect.arrayContaining(['cloudSettings', 'slicerPresets', 'slicer-pipelines', 'filamentPresets', 'slicerLoadedFilaments']),
    );
  });

  it('a Bambu push that lost a copy says the next push saves a new one', async () => {
    server.use(
      http.get('/api/v1/cloud/status', () => HttpResponse.json({ is_authenticated: true })),
      http.post('/api/v1/filament-families/:id/push', () =>
        HttpResponse.json({
          results: [
            {
              name: 'Poly PETG B @P1S',
              status: 'error',
              setting_id: null,
              detail: 'Failed to update setting: no. The previous version could not be restored.',
              references_left_behind: ['database_lost'],
            },
          ],
        }),
      ),
    );
    render(<AuthoredFamiliesSection />);
    const bambu = await screen.findByRole('button', { name: /Bambu/ });
    await waitFor(() => expect(bambu).toBeEnabled());

    fireEvent.click(bambu);

    // No Create here: the push saves a new copy next time, and what named the lost one is pointed at it.
    expect(await screen.findByText(/still name the cloud copy that was lost – push again/)).toBeInTheDocument();
    expect(screen.queryByText(/Create saves it again/)).not.toBeInTheDocument();
  });

  it('deleting a family with its cloud copies reads the cloud lists again', async () => {
    server.use(
      http.delete('/api/v1/filament-families/:id', ({ request }) => {
        expect(new URL(request.url).searchParams.get('also_cloud')).toBe('true');
        return HttpResponse.json({ presets_deleted: 1, cloud_deleted: 1 });
      }),
    );
    render(<><AuthoredFamiliesSection /><CaptureQueryClient /></>);
    fireEvent.click(await screen.findByRole('button', { name: 'Delete family' }));
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Also delete the pushed cloud copies' }));
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));

    await waitFor(() => {
      const keys = invalidate.mock.calls.map(([filters]) => (filters as { queryKey?: unknown[] }).queryKey?.[0]);
      expect(keys).toEqual(
        expect.arrayContaining(['cloudSettings', 'slicerPresets', 'slicer-pipelines', 'filamentPresets', 'slicerLoadedFilaments']),
      );
    });
  });
});
