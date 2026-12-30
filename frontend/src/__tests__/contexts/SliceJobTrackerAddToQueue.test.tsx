/**
 * "Add to queue" on the finished slice's toast (upstream #3880).
 *
 * The "Sliced X" toast carries an action that opens the queue's print dialog for the file the slice produced:
 * a library file, or an archive when an archive was re-sliced. It is offered only to someone who may queue
 * prints (and, for an archive, reprint it), and the toast stays up long enough to be clicked.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { api } from '../../api/client';
import { SliceJobTrackerProvider, useSliceJobTracker, type TrackedJobKind } from '../../contexts/SliceJobTrackerContext';
import { ToastProvider } from '../../contexts/ToastContext';

let granted = new Set<string>();
vi.mock('../../contexts/AuthContext', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../contexts/AuthContext')>()),
  useAuth: () => ({ hasPermission: (permission: string) => granted.has(permission) }),
}));

// The real dialog has its own tests; here only what it was opened for matters, and whether it is a fresh
// mount (the dialog keeps its answers in state: a second pick of one file must not inherit the first's).
const mounts = vi.hoisted(() => ({ count: 0 }));
vi.mock('../../components/PrintModal', async () => {
  const { useState } = await import('react');
  return {
    PrintModal: (props: {
      libraryFileId?: number;
      archiveId?: number;
      archiveName: string;
      mode: string;
      onClose: () => void;
    }) => {
      const [mount] = useState(() => ++mounts.count);
      return (
        <>
          <div data-testid="print-modal" data-mount={mount}>
            {props.mode}|file={props.libraryFileId ?? ''}|archive={props.archiveId ?? ''}|{props.archiveName}
          </div>
          <button type="button" onClick={props.onClose}>
            close dialog
          </button>
        </>
      );
    },
  };
});

function Harness({
  kind,
  onReady,
  jobs = [7],
}: {
  kind: TrackedJobKind;
  onReady: (track: () => void) => void;
  jobs?: number[];
}) {
  const { trackJob } = useSliceJobTracker();
  onReady(() => jobs.forEach((job) => trackJob(job, kind, 'Part.3mf')));
  return null;
}

const sliced = (result: Record<string, unknown> | undefined, kind = 'library_file') => ({
  job_id: 7,
  status: 'completed',
  kind,
  progress: null,
  result: result && { print_time_seconds: 60, filament_used_g: 1, filament_used_mm: 1, used_embedded_settings: false, ...result },
});

async function finish(state: ReturnType<typeof sliced>, kind: TrackedJobKind = 'libraryFile') {
  vi.spyOn(api, 'getSliceJob').mockResolvedValue(state as never);
  let track: (() => void) | null = null;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ToastProvider>
        <SliceJobTrackerProvider>
          <Harness kind={kind} onReady={(fn) => (track = fn)} />
        </SliceJobTrackerProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
  act(() => track!());
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1600);
  });
}

const action = () => screen.queryByRole('button', { name: 'Add to queue' });

beforeEach(() => {
  vi.useFakeTimers();
  granted = new Set(['queue:create', 'archives:reprint_own']);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('SliceJobTracker – "Add to queue" on the finished toast', () => {
  it('opens the queue dialog for the library file the slice produced, and the click closes the toast', async () => {
    await finish(sliced({ library_file_id: 55, name: 'Part%20(H2D).gcode.3mf' }));

    expect(screen.getByText(/Sliced Part\.3mf/)).toBeDefined();
    expect(screen.queryByTestId('print-modal')).toBeNull();
    act(() => action()!.click());

    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=55|archive=|Part (H2D).gcode.3mf');
    expect(action()).toBeNull();
  });

  it('stays up longer than a plain toast, so it can be clicked', async () => {
    await finish(sliced({ library_file_id: 56, name: 'Part.gcode.3mf' }));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(action()).not.toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6000);
    });
    expect(action()).toBeNull();
  });

  it('opens the dialog on the archive when an archive was re-sliced', async () => {
    await finish(sliced({ archive_id: 9, name: 'Old print.gcode.3mf' }, 'archive'), 'archive');

    act(() => action()!.click());
    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=|archive=9|Old print.gcode.3mf');
  });

  it('is offered on the warning when the slice landed in the library instead of the external folder', async () => {
    await finish(sliced({ library_file_id: 58, name: 'Part.gcode.3mf', external_write_fallback: 'read_only' }));

    expect(screen.getByText(/could not be written to the external folder/)).toBeDefined();
    act(() => action()!.click());
    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=58|archive=|Part.gcode.3mf');
  });

  it('says that somebody else’s file did not go into the product', async () => {
    await finish(sliced({ library_file_id: 59, name: 'Part.gcode.3mf', not_joined: true }));

    expect(screen.getByText(/Sliced Part\.3mf\. The same slice was already another person’s file/)).toBeDefined();
    expect(action()).not.toBeNull();
  });

  it.each([
    ['without queue:create', ['archives:reprint_all'], 'libraryFile' as const, { library_file_id: 57 }],
    ['for a re-sliced archive without a reprint right', ['queue:create'], 'archive' as const, { archive_id: 9 }],
  ])('is not offered %s', async (_case, rights, kind, result) => {
    granted = new Set(rights);
    await finish(sliced({ ...result, name: 'Part.gcode.3mf' }, kind === 'archive' ? 'archive' : 'library_file'), kind);

    expect(screen.getByText(/Sliced Part\.3mf/)).toBeDefined();
    expect(action()).toBeNull();
  });

  it("opens a later toast's dialog after the one being answered, never in its place", async () => {
    vi.spyOn(api, 'getSliceJob').mockImplementation(
      async (job: number) => ({ ...sliced({ library_file_id: job === 7 ? 55 : 56, name: `File${job}.gcode.3mf` }), job_id: job }) as never,
    );
    let track: (() => void) | null = null;
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ToastProvider>
          <SliceJobTrackerProvider>
            <Harness kind="libraryFile" jobs={[7, 8]} onReady={(fn) => (track = fn)} />
          </SliceJobTrackerProvider>
        </ToastProvider>
      </QueryClientProvider>,
    );
    act(() => track!());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });

    const [first, second] = screen.getAllByRole('button', { name: 'Add to queue' });
    act(() => first.click());
    act(() => second.click());
    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=55|archive=|File7.gcode.3mf');

    act(() => screen.getByRole('button', { name: 'close dialog' }).click());
    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=56|archive=|File8.gcode.3mf');
    act(() => screen.getByRole('button', { name: 'close dialog' }).click());
    expect(screen.queryByTestId('print-modal')).toBeNull();
  });

  it('opens a fresh dialog when the same file is picked twice', async () => {
    vi.spyOn(api, 'getSliceJob').mockImplementation(
      async (job: number) => ({ ...sliced({ library_file_id: 55, name: 'Part.gcode.3mf' }), job_id: job }) as never,
    );
    let track: (() => void) | null = null;
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <ToastProvider>
          <SliceJobTrackerProvider>
            <Harness kind="libraryFile" jobs={[7, 8]} onReady={(fn) => (track = fn)} />
          </SliceJobTrackerProvider>
        </ToastProvider>
      </QueryClientProvider>,
    );
    act(() => track!());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });

    const [first, second] = screen.getAllByRole('button', { name: 'Add to queue' });
    act(() => first.click());
    act(() => second.click());
    const firstMount = screen.getByTestId('print-modal').getAttribute('data-mount');

    act(() => screen.getByRole('button', { name: 'close dialog' }).click());
    expect(screen.getByTestId('print-modal').textContent).toBe('add-to-queue|file=55|archive=|Part.gcode.3mf');
    expect(screen.getByTestId('print-modal').getAttribute('data-mount')).not.toBe(firstMount);
  });

  it('is not offered when the job has no result to print', async () => {
    await finish(sliced(undefined));

    expect(screen.getByText(/Sliced Part\.3mf/)).toBeDefined();
    expect(action()).toBeNull();
  });

  it.each([
    ['library files', { library_file_id: 60, library_file_ids: [60, 61, 62] }, 'libraryFile'],
    ['archives', { archive_id: 60, archive_ids: [60, 61, 62] }, 'archive'],
  ] as const)('says how many %s a slice made, one per plate, and offers no single one', async (_, result, kind) => {
    await finish(sliced({ name: 'Part - plate 1.gcode.3mf', ...result }, kind === 'archive' ? 'archive' : 'library_file'), kind);

    expect(screen.getByText('Sliced Part.3mf into 3 files')).toBeDefined();
    expect(action()).toBeNull();
  });

  it('names the plate being sliced while the files are made one by one', async () => {
    await finish({
      ...sliced(undefined),
      status: 'running',
      progress: {
        stage: 'Generating G-code', total_percent: 40, plate_percent: 40, plate_index: 2, plate_count: 1, updated_at: 0,
        multi_plate_index: 2, multi_plate_count: 3,
      },
    } as never);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1100);
    });
    expect(screen.getByText(/^Plate 2 of 3 – Part\.3mf – Generating G-code \(40%\)/)).toBeDefined();
  });
});
