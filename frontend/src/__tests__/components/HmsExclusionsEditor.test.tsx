/**
 * The farm's «not downtime» HMS list: a row shows its own note, else the HMS
 * catalogue's text of a code it matches -- an example when the pattern covers
 * several codes.
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { HmsExclusionsEditor } from '../../components/downtime/HmsExclusionsEditor';

const row = (id: number, pattern: string, note: string | null, description: string | null, seeded: boolean) => ({
  id,
  pattern,
  note,
  description,
  seeded,
  created_at: '2026-12-01T10:00:00',
});

beforeEach(() => {
  server.use(
    http.get('/api/v1/downtime/hms-exclusions', () =>
      HttpResponse.json([
        row(1, '12??2?0000020001', null, 'AMS lite Slot 1 filament has run out; please insert a new filament.', true),
        row(2, '0300120000010099', 'Ours', 'Heatbed temperature is abnormal.', false),
        row(3, '0500400000020004', null, 'Device is busy.', true),
        row(4, '0C00010000010099', null, null, false),
      ]),
    ),
  );
});

describe('HmsExclusionsEditor', () => {
  it('shows a built-in code by the catalogue text, as an example for a pattern', async () => {
    render(<HmsExclusionsEditor />);

    expect(
      await screen.findByText('For example: AMS lite Slot 1 filament has run out; please insert a new filament.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Device is busy.')).toBeInTheDocument();
  });

  it('keeps a row’s own note over the catalogue text', async () => {
    render(<HmsExclusionsEditor />);

    expect(await screen.findByText('Ours')).toBeInTheDocument();
    expect(screen.queryByText('Heatbed temperature is abnormal.')).not.toBeInTheDocument();
    expect(screen.getByText('0C00010000010099')).toBeInTheDocument();
  });
});
