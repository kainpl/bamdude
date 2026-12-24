import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useStreamStop } from '../../hooks/useStreamStop';
import { printerSource, standaloneSource } from '../../utils/cameraSource';

describe('useStreamStop', () => {
  let sent: string[];

  beforeEach(() => {
    sent = [];
    vi.spyOn(global, 'fetch').mockImplementation((url) => {
      sent.push(String(url));
      return Promise.resolve(new Response(null, { status: 200 }));
    });
  });
  afterEach(() => vi.restoreAllMocks());

  const mount = (source = printerSource(3)) =>
    renderHook(({ viewer, streaming }) => useStreamStop(source, viewer, streaming), {
      initialProps: { viewer: 'first', streaming: true },
    });

  it('names every stream the view opened, not only the last', () => {
    const { result, rerender } = mount();
    rerender({ viewer: 'second', streaming: true });
    act(() => result.current());
    expect(sent).toEqual(['/api/v1/printers/3/camera/stop?viewer=first&viewer=second']);
  });

  it('does not name an id no stream was opened under', () => {
    const { result, rerender } = mount(standaloneSource(5));
    rerender({ viewer: 'snapshotOnly', streaming: false });
    act(() => result.current());
    expect(sent).toEqual(['/api/v1/cameras/5/stop?viewer=first']);
  });

  it('remembers a bounded number of them', () => {
    const { result, rerender } = mount();
    for (let index = 0; index < 40; index += 1) rerender({ viewer: `viewer${index}`, streaming: true });
    act(() => result.current());
    const viewers = new URL(sent[0], 'http://farm').searchParams.getAll('viewer');
    expect(viewers).toHaveLength(16);
    expect(viewers.at(-1)).toBe('viewer39');
  });
});
