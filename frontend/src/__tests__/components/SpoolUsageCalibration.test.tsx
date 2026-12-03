/**
 * A calibration print's charge is in the spool's history as «Calibration» — its filament
 * is charged, but its run is no archive entry (vault calibration-print-not-an-archive-entry-spec).
 */

import { describe, it, expect } from 'vitest';
import { screen } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { render } from '../utils';
import { server } from '../mocks/server';
import { SpoolUsageHistory } from '../../components/SpoolUsageHistory';

const row = (id: number, print_name: string, is_calibration: boolean) => ({
  id,
  spool_id: 5,
  printer_id: 1,
  print_name,
  weight_used: 3,
  percent_used: 1,
  status: 'completed',
  cost: null,
  archive_id: 100 + id,
  is_calibration,
  created_at: '2026-12-03T10:00:00',
});

describe('SpoolUsageHistory', () => {
  it('names a calibration charge «Calibration», not by its file', async () => {
    server.use(
      http.get('/api/v1/inventory/spools/5/usage', () =>
        HttpResponse.json([row(1, 'calibration_pa_line_20261203', true), row(2, 'Bracket', false)]),
      ),
    );
    render(<SpoolUsageHistory spoolId={5} />);

    expect(await screen.findByText('Bracket')).toBeInTheDocument();
    expect(screen.getByText('Calibration')).toBeInTheDocument();
    expect(screen.queryByText('calibration_pa_line_20261203')).toBeNull();
  });
});
