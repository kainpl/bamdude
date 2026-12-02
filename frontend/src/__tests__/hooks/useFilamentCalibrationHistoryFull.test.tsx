/**
 * Bambu Studio's 16-results question, asked in its manual PA branch (`PressureAdvanceWizard::on_cali_start`):
 * a `pa_history_full` refusal is held for the operator instead of shown as an error,
 * and "continue anyway" resends the same start with `allow_full_pa_history`.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/client')>();
  return {
    ...actual,
    api: {
      getCalibrationCapabilities: vi.fn().mockResolvedValue(undefined),
      listActiveSessions: vi.fn().mockResolvedValue([]),
      getCalibrationSession: vi.fn(),
      startCalibrationSession: vi.fn(),
      cancelCalibrationSession: vi.fn(),
      submitAutoResult: vi.fn(),
      submitManualResult: vi.fn(),
    },
  };
});

import { api, ApiError } from '../../api/client';
import { useFilamentCalibration } from '../../hooks/useFilamentCalibration';

const start = api.startCalibrationSession as unknown as ReturnType<typeof vi.fn>;

const body = {
  cali_mode: 'pa_line' as const,
  method: 'manual' as const,
  nozzle_diameter: 0.4,
  nozzle_volume_type: 'standard' as const,
  extruder_id: 0,
  filaments: [],
};

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
}

describe('PA history full', () => {
  beforeEach(() => start.mockReset());

  it('holds the refusal for the operator, then resends with allow_full_pa_history', async () => {
    start.mockRejectedValueOnce(new ApiError('full', 409, 'pa_history_full'));
    start.mockResolvedValueOnce({ id: 7, status: 'running' });
    const { result } = renderHook(() => useFilamentCalibration(1, true), { wrapper });

    await act(async () => {
      await result.current.startSession(body).catch(() => undefined);
    });
    expect(result.current.historyFullPending).toBe(true);
    expect(result.current.errorMsg).toBeNull();
    expect(start.mock.calls[0][1]).not.toHaveProperty('allow_full_pa_history');

    act(() => result.current.confirmHistoryFull());
    await waitFor(() => expect(start).toHaveBeenCalledTimes(2));
    expect(start.mock.calls[1][1]).toMatchObject({ allow_full_pa_history: true });
    await waitFor(() => expect(result.current.step).toBe('running'));
    expect(result.current.historyFullPending).toBe(false);
  });

  it('dismiss drops the held start; any other refusal is an error', async () => {
    start.mockRejectedValueOnce(new ApiError('full', 409, 'pa_history_full'));
    start.mockRejectedValueOnce(new ApiError('A 0.2 mm nozzle…', 409, 'auto_pa_nozzle_0_2'));
    const { result } = renderHook(() => useFilamentCalibration(1, true), { wrapper });

    await act(async () => {
      await result.current.startSession(body).catch(() => undefined);
    });
    act(() => result.current.dismissHistoryFull());
    expect(result.current.historyFullPending).toBe(false);

    await act(async () => {
      await result.current.startSession(body).catch(() => undefined);
    });
    expect(result.current.historyFullPending).toBe(false);
    expect(result.current.errorMsg).toBe('A 0.2 mm nozzle…');
  });
});
