/** The preset list holds the presets of the slicer that slices: it is read again when that slicer changes. */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, type SlicerHealth } from '../../api/client';
import { useSlicerHealth } from '../../hooks/useSlicerHealth';

const installed: SlicerHealth = { healthy: false, source: 'installed', url: null, state: 'presets_downloading', version: '2.5.4' };
const ready: SlicerHealth = { ...installed, healthy: true, state: 'ready' };
const sidecar: SlicerHealth = { healthy: true, source: 'sidecar', url: 'http://nas:3003', version: '2.5.4' };

/** Mounts the hook, answers with `first` and then with `second`; how the preset list stands after each. */
async function afterEachAnswer(first: SlicerHealth, second: SlicerHealth) {
  const client = new QueryClient();
  const asked = vi.spyOn(api, 'getSlicerHealth').mockResolvedValueOnce(first).mockResolvedValue(second);
  client.setQueryData(['slicerPresets', 'somebody'], {});
  const stale = () => client.getQueryState(['slicerPresets', 'somebody'])?.isInvalidated;
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useSlicerHealth('orcaslicer'), { wrapper });
  await waitFor(() => expect(result.current.data).toEqual(first));
  const before = stale();
  await result.current.refetch();
  expect(asked).toHaveBeenCalledTimes(2);
  return [before, stale()];
}

afterEach(() => vi.restoreAllMocks());

describe('useSlicerHealth', () => {
  it.each([
    ['became ready', installed, ready],
    ['was updated', ready, { ...ready, version: '2.5.5' }],
    ['runs somewhere else now', ready, sidecar],
    ['came back', { ...sidecar, healthy: false }, sidecar],
  ])('has the presets read again when the slicer %s', async (_, first, second) => {
    expect(await afterEachAnswer(first, second)).toEqual([false, true]);
  });

  it('leaves them alone while the slicer stays as it is', async () => {
    const downloading = { ...installed, downloaded_bytes: 1 };
    expect(await afterEachAnswer(downloading, { ...downloading, downloaded_bytes: 2 })).toEqual([false, false]);
  });
});
