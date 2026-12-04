/**
 * The 3D tab of a STEP file (spec step-3d-viewer-mesh §8): it shows the view mesh the server made, never the
 * original; a mesh that is not ready is explained, and "Prepare 3D" is offered only to whoever may run the job.
 * Every way the job ends has its own sentence and reads the file's state again.
 */

import { act, screen, waitFor, fireEvent } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { StepViewMeshPane, type StepViewMeshPaneState } from '../../components/StepViewMeshPane';
import i18n from '../../i18n';
import { server } from '../mocks/server';
import { render } from '../utils';

interface ViewerProps {
  url: string;
  fileType?: string;
  maxTriangles?: number;
  onLoadFailure?: (failure: { status: number; code: string | null }) => void;
}

const viewers: ViewerProps[] = [];
vi.mock('../../components/ModelViewer', () => ({
  ModelViewer: (props: ViewerProps) => {
    viewers.push(props);
    return <div data-testid="model-viewer" />;
  },
}));

const JOBS = '/api/v1/library/thumbnail-jobs';
const EPOCH = 'e'.repeat(32);
const caps = (fileId: number) => `/api/v1/library/files/${fileId}/capabilities`;
const tr = (key: string, options?: Record<string, unknown>) => i18n.t(`modelViewer.stepMesh.${key}`, options);

function capabilities(viewMesh: string) {
  return {
    has_model: true,
    has_gcode: false,
    has_source: false,
    build_volume: { x: 256, y: 256, z: 256 },
    filament_colors: [],
    view_mesh: viewMesh,
  };
}

function pane(fileId: number, state: StepViewMeshPaneState, jobOptions = { pollMs: 10, maxMs: 60_000 }) {
  return (
    <StepViewMeshPane
      fileId={fileId}
      initialState={state}
      buildVolume={{ x: 256, y: 256, z: 256 }}
      theme="dark"
      exportFilename="part"
      jobOptions={jobOptions}
    />
  );
}

function reader(permissions: string[]) {
  server.use(
    http.get('/api/v1/auth/me', () =>
      HttpResponse.json({
        id: 2,
        username: 'reader',
        role: 'user',
        is_active: true,
        is_admin: false,
        groups: [],
        permissions,
        created_at: '2026-01-01T00:00:00Z',
      }),
    ),
  );
}

function queued(fileId = 7) {
  return http.post(JOBS, () =>
    HttpResponse.json(
      { jobs_epoch: EPOCH, results: [{ file_id: fileId, receipt_id: 'r1', state: 'queued', error_code: null }], next_after_id: null },
      { status: 202 },
    ),
  );
}

function rereads(fileId: number, viewMesh: string) {
  const seen = vi.fn();
  server.use(
    http.get(caps(fileId), () => {
      seen();
      return HttpResponse.json(capabilities(viewMesh));
    }),
  );
  return seen;
}

beforeEach(() => {
  viewers.length = 0;
});

describe('StepViewMeshPane', () => {
  it('a ready mesh opens in the viewer as a bounded STL from the view-mesh route', async () => {
    render(pane(7, 'ready'));
    expect(await screen.findByTestId('model-viewer')).toBeInTheDocument();
    const props = viewers.at(-1)!;
    expect(props.url).toBe('/api/v1/library/files/7/view-mesh');
    expect(props.fileType).toBe('stl');
    expect(props.maxTriangles).toBe(180_000);
    expect(screen.getByText(tr('caption'))).toBeInTheDocument();
  });

  it('never hands the original STEP to the viewer, in any state', async () => {
    for (const state of ['ready', 'missing', 'stale', 'too_large', 'source_unverified', 'probe_failed'] as const) {
      const { unmount } = render(pane(7, state));
      await act(async () => {});
      unmount();
    }
    expect(viewers.length).toBeGreaterThan(0);
    for (const props of viewers) expect(props.url).toMatch(/\/view-mesh$/);
  });

  it('own_reader_sees_missing_without_button', async () => {
    reader(['library:read_own']);
    render(pane(7, 'missing'));
    expect(await screen.findByText(tr('missing'))).toBeInTheDocument();
    await act(async () => {});
    expect(screen.queryByRole('button', { name: tr('prepare') })).not.toBeInTheDocument();
    expect(screen.queryByTestId('model-viewer')).not.toBeInTheDocument();
  });

  it('whoever may update every file sees "Prepare 3D" for a missing or stale mesh', async () => {
    reader(['library:read_all', 'library:update_all']);
    const { unmount } = render(pane(7, 'missing'));
    expect(await screen.findByRole('button', { name: tr('prepare') })).toBeInTheDocument();
    unmount();
    render(pane(7, 'stale'));
    expect(await screen.findByText(tr('stale'))).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: tr('prepare') })).toBeInTheDocument();
  });

  it.each([
    ['too_large', 'tooLarge'],
    ['source_unverified', 'sourceUnverified'],
    ['probe_failed', 'probeFailed'],
  ] as const)('%s is explained without a button', async (state, key) => {
    render(pane(7, state));
    expect(await screen.findByText(tr(key))).toBeInTheDocument();
    await act(async () => {});
    expect(screen.queryByRole('button', { name: tr('prepare') })).not.toBeInTheDocument();
  });

  it('a 202 with no results says nothing was queued for the file and reads it again', async () => {
    const seen = rereads(7, 'missing');
    server.use(http.post(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, results: [], next_after_id: null }, { status: 202 })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByText(tr('prepareEmpty'))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a file that left meanwhile loses its Prepare button after an empty 202', async () => {
    rereads(7, 'source_unverified');
    server.use(http.post(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, results: [], next_after_id: null }, { status: 202 })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByText(tr('sourceUnverified'))).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: tr('prepare') })).not.toBeInTheDocument();
  });

  it('a refusal without a receipt names its reason', async () => {
    server.use(
      http.post(JOBS, () =>
        HttpResponse.json(
          { jobs_epoch: EPOCH, results: [{ file_id: 7, receipt_id: null, state: null, error_code: 'queue_full' }], next_after_id: null },
          { status: 202 },
        ),
      ),
    );
    const seen = rereads(7, 'missing');
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    const reason = i18n.t('fileManager.stepThumbnail.reasons.queue_full');
    expect(await screen.findByText(tr('prepareNotQueued', { reason }))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a success reads the file again and opens the mesh once it is ready', async () => {
    const seen = rereads(7, 'ready');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'succeeded', error_code: null }], missing: [] })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByTestId('model-viewer')).toBeInTheDocument();
    expect(seen).toHaveBeenCalled();
  });

  it('a success that still leaves no ready mesh keeps the explanation', async () => {
    const seen = rereads(7, 'missing');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'succeeded', error_code: null }], missing: [] })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    await waitFor(() => expect(seen).toHaveBeenCalled());
    expect(await screen.findByText(tr('missing'))).toBeInTheDocument();
    expect(screen.queryByTestId('model-viewer')).not.toBeInTheDocument();
  });

  it('a canceled job says so and reads the file again', async () => {
    const seen = rereads(7, 'missing');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'canceled', error_code: null }], missing: [] })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByText(tr('prepareCanceled'))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a canceled job whose file another job made ready keeps its notice beside the mesh', async () => {
    rereads(7, 'ready');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'canceled', error_code: null }], missing: [] })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByTestId('model-viewer')).toBeInTheDocument();
    expect(screen.getByText(tr('prepareCanceled'))).toBeInTheDocument();
  });

  it('a prepared mesh tells the page that the file has a new picture', async () => {
    rereads(7, 'ready');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'succeeded', error_code: null }], missing: [] })));
    const onPrepared = vi.fn();
    render(
      <StepViewMeshPane fileId={7} initialState="missing" jobOptions={{ pollMs: 10, maxMs: 60_000 }} onPrepared={onPrepared} />,
    );
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    await waitFor(() => expect(onPrepared).toHaveBeenCalledWith(7));
  });

  it('a failed job names its reason and reads the file again', async () => {
    const seen = rereads(7, 'missing');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'failed', error_code: 'cad_unavailable' }], missing: [] })));
    render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    const reason = i18n.t('fileManager.stepThumbnail.reasons.cad_unavailable');
    expect(await screen.findByText(tr('prepareFailed', { reason }))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a job of an earlier session (410) says it is gone and reads the file again', async () => {
    const seen = rereads(7, 'stale');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ detail: { error: 'preview_job_expired', message: 'x' } }, { status: 410 })));
    render(pane(7, 'stale'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByText(tr('prepareGone'))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a job followed past its bound says it timed out and reads the file again', async () => {
    const seen = rereads(7, 'missing');
    server.use(queued(), http.get(JOBS, () => HttpResponse.json({ jobs_epoch: EPOCH, receipts: [{ receipt_id: 'r1', file_id: 7, state: 'queued', error_code: null }], missing: [] })));
    render(pane(7, 'missing', { pollMs: 10, maxMs: 40 }));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    expect(await screen.findByText(tr('prepareTimedOut'))).toBeInTheDocument();
    await waitFor(() => expect(seen).toHaveBeenCalled());
  });

  it('a 404 missing from a ready mesh turns into the missing state with its button', async () => {
    render(pane(7, 'ready'));
    await screen.findByTestId('model-viewer');
    act(() => viewers.at(-1)!.onLoadFailure!({ status: 404, code: 'missing' }));
    expect(await screen.findByText(tr('missing'))).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: tr('prepare') })).toBeInTheDocument();
    expect(screen.queryByTestId('model-viewer')).not.toBeInTheDocument();
  });

  it('any other load failure says the view could not be loaded', async () => {
    render(pane(7, 'ready'));
    await screen.findByTestId('model-viewer');
    act(() => viewers.at(-1)!.onLoadFailure!({ status: 500, code: null }));
    expect(await screen.findByText(tr('failedToLoad'))).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: tr('prepare') })).not.toBeInTheDocument();
  });

  it("a late answer for the previous file is not applied to the next one", async () => {
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    const polled = vi.fn();
    server.use(
      http.post(JOBS, async () => {
        await held;
        return HttpResponse.json({ jobs_epoch: EPOCH, results: [], next_after_id: null }, { status: 202 });
      }),
      http.get(JOBS, () => { polled(); return HttpResponse.json({ jobs_epoch: EPOCH, receipts: [], missing: [] }); }),
    );
    const { rerender } = render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    rerender(pane(8, 'stale'));
    expect(await screen.findByText(tr('stale'))).toBeInTheDocument();
    await act(async () => { release(); await new Promise((r) => setTimeout(r, 30)); });
    expect(screen.queryByText(tr('prepareEmpty'))).not.toBeInTheDocument();
    expect(polled).not.toHaveBeenCalled();
  });

  it('an answer that lands after the pane is gone changes nothing', async () => {
    let release: () => void = () => {};
    const held = new Promise<void>((resolve) => { release = resolve; });
    const polled = vi.fn();
    server.use(
      http.post(JOBS, async () => {
        await held;
        return HttpResponse.json(
          { jobs_epoch: EPOCH, results: [{ file_id: 7, receipt_id: 'r1', state: 'queued', error_code: null }], next_after_id: null },
          { status: 202 },
        );
      }),
      http.get(JOBS, () => { polled(); return HttpResponse.json({ jobs_epoch: EPOCH, receipts: [], missing: [] }); }),
    );
    const { unmount } = render(pane(7, 'missing'));
    fireEvent.click(await screen.findByRole('button', { name: tr('prepare') }));
    unmount();
    await act(async () => { release(); await new Promise((r) => setTimeout(r, 40)); });
    expect(polled).not.toHaveBeenCalled();
  });
});
