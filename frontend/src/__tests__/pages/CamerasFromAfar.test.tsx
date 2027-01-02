/** From afar a camera shows pictures: no page opens its stream, and the wall stays at home. */
import { act, screen, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { Route, Routes } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { EmbeddedCameraViewer } from '../../components/EmbeddedCameraViewer';
import { CameraPage } from '../../pages/CameraPage';
import { CamWallPage } from '../../pages/CamWallPage';
import { StreamOverlayPage } from '../../pages/StreamOverlayPage';
import { printerSource } from '../../utils/cameraSource';
import { setFromAfar } from '../../utils/fromAfar';
import { server } from '../mocks/server';
import { spyOnStreamSrc } from '../streamImgSpy';
import { render } from '../utils';

let streams: ReturnType<typeof spyOnStreamSrc>;
let pictures = 0;

beforeEach(() => {
  pictures = 0;
  streams = spyOnStreamSrc();
  HTMLImageElement.prototype.decode = async () => {};
  URL.createObjectURL = () => 'blob:picture';
  URL.revokeObjectURL = () => {};
  server.use(
    http.get('*/api/v1/auth/status', () => HttpResponse.json({ auth_enabled: true, requires_setup: false, remote: true })),
    http.get('/api/v1/printers/:id', () => HttpResponse.json({ id: 1, name: 'X1 Carbon', model: 'X1C', camera_rotation: 0 })),
    http.get('/api/v1/printers/:id/status', () => HttpResponse.json({ connected: true, state: 'RUNNING', progress: 40 })),
    http.post('/api/v1/printers/camera/stream-token', () => HttpResponse.json({ token: 'camera-token' })),
    http.post('/api/v1/printers/:id/camera/stop', () => HttpResponse.json({})),
    http.get('/api/v1/printers/:id/camera/snapshot', () => {
      pictures += 1;
      return new HttpResponse(new Uint8Array([1]), { headers: { 'Content-Type': 'image/jpeg' } });
    }),
  );
});
afterEach(() => {
  streams.restore();
  setFromAfar(false);
  vi.useRealTimers();
  window.history.pushState({}, '', '/');
});

const at = (address: string, path: string, page: React.ReactElement) => {
  window.history.pushState({}, '', address);
  return render(<Routes><Route path={path} element={page} /></Routes>);
};

it('the camera page shows a picture every three seconds', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  at('/camera/1', '/camera/:printerId', <CameraPage />);
  await waitFor(() => expect(pictures).toBe(1));
  expect(await screen.findByText('From afar – a picture every 3 s')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Live' })).toBeNull();
  expect(screen.queryByText(/Capturing|Connecting/)).toBeNull();
  await act(async () => { await vi.advanceTimersByTimeAsync(3100); });
  await waitFor(() => expect(pictures).toBe(2));
  expect(streams.records).toEqual([]);
});

it('so does the floating window', async () => {
  setFromAfar(true);
  render(<EmbeddedCameraViewer source={printerSource(1)} name="X1 Carbon" onClose={() => {}} />);
  await waitFor(() => expect(pictures).toBe(1));
  expect(screen.getByText('From afar – a picture every 3 s')).toBeInTheDocument();
  expect(streams.records).toEqual([]);
});

it('the stream overlay keeps its figures and shows no camera', async () => {
  setFromAfar(true);
  at('/overlay/1', '/overlay/:printerId', <StreamOverlayPage />);
  await screen.findByText(/40\s*%/);
  expect(streams.records).toEqual([]);
  expect(pictures).toBe(0);
});

it('the wall says where it opens', async () => {
  setFromAfar(true);
  at('/camwall', '/camwall', <CamWallPage />);
  expect(await screen.findByText('The camera wall opens at home only.')).toBeInTheDocument();
  expect(pictures).toBe(0);
});
