/**
 * Pictures take a media token, the camera takes the camera token (audit D9 a2,
 * upstream 816f073a).
 *
 * A browser cannot put an Authorization header on an `<img src>`, so every
 * picture URL carries a token. Two exist now, and they are not interchangeable:
 * the camera routes refuse a media token and every other picture refuses a
 * camera token. So a URL builder, the retrofit that stamps a token onto images
 * rendered before it arrived, and the recovery after a failed load all have to
 * pick by PATH.
 *
 * And the media token is for every signed-in user: the camera token costs
 * `camera:view`, and asking for it without that permission was a 403 on every
 * page load for everyone else.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import {
  api,
  isCameraMediaPath,
  setMediaToken,
  setStreamToken,
  withMediaToken,
} from '../../api/client';
import {
  MEDIA_RETRY_DELAYS_MS,
  mediaRetryStarted,
  rewriteMediaSrcWithToken,
  useStreamTokenSync,
} from '../../hooks/useCameraStreamToken';

const auth = vi.hoisted(() => ({ canViewCamera: false }));

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({
    user: { id: 7, username: 'viewer' },
    hasPermission: (p: string) => (p === 'camera:view' ? auth.canViewCamera : true),
  }),
}));

afterEach(() => {
  setMediaToken(null);
  setStreamToken(null);
  vi.restoreAllMocks();
});

describe('withMediaToken', () => {
  it('stamps a same-origin API path', () => {
    setMediaToken('M1');
    expect(withMediaToken('/api/v1/archives/5/plate-thumbnail/1')).toBe('/api/v1/archives/5/plate-thumbnail/1?token=M1');
    expect(withMediaToken('/api/v1/archives/5/thumbnail?v=2')).toBe('/api/v1/archives/5/thumbnail?v=2&token=M1');
  });

  it('leaves what is not an API path alone', () => {
    setMediaToken('M1');
    expect(withMediaToken('data:image/png;base64,AAAA')).toBe('data:image/png;base64,AAAA');
    expect(withMediaToken('blob:http://x/123')).toBe('blob:http://x/123');
    expect(withMediaToken('https://makerworld.bblmw.com/a.png')).toBe('https://makerworld.bblmw.com/a.png');
  });

  it('returns the URL bare until the token has arrived', () => {
    expect(withMediaToken('/api/v1/archives/5/thumbnail')).toBe('/api/v1/archives/5/thumbnail');
  });
});

describe('isCameraMediaPath', () => {
  it.each([
    '/api/v1/printers/3/camera/stream?fps=10',
    '/api/v1/printers/3/camera/snapshot',
    '/api/v1/cameras/2/stream',
    '/api/v1/cameras/2/snapshot?x=1',
    '/api/v1/printers/3/camera/plate-detection/references/0/thumbnail',
  ])('%s is the camera', (path) => {
    expect(isCameraMediaPath(path)).toBe(true);
  });

  it.each([
    '/api/v1/printers/3/camera-cover',
    '/api/v1/archives/5/thumbnail',
    '/api/v1/library/files/9/card-file/Auxiliaries/a.png',
    '/api/v1/projects/4/cover-image',
  ])('%s is not the camera', (path) => {
    expect(isCameraMediaPath(path)).toBe(false);
  });
});

describe('the URL builders pick the token by what they serve', () => {
  beforeEach(() => {
    setMediaToken('MEDIA');
    setStreamToken('CAMERA');
  });

  it.each([
    ['archive thumbnail', () => api.getArchiveThumbnail(5)],
    ['archive plate thumbnail', () => api.getArchivePlateThumbnail(5, 1)],
    ['archive plate preview', () => api.getArchivePlatePreview(5)],
    ['archive timelapse', () => api.getArchiveTimelapse(5)],
    ['archive QR code', () => api.getArchiveQRCodeUrl(5)],
    ['archive project image', () => api.getArchiveProjectImageUrl(5, 'Metadata/pick_1.png')],
    // No longer anonymous: a notification links a short-lived copy of its own.
    ['archive photo', () => api.getArchivePhotoUrl(5, 'finish_1.jpg')],
    ['library thumbnail', () => api.getLibraryFileThumbnailUrl(9)],
    ['library plate thumbnail', () => api.getLibraryFilePlateThumbnail(9, 1)],
    ['MakerWorld import cover', () => api.getMakerworldImportCoverUrl(9)],
    ['product picture', () => api.getProductAttachmentImageUrl(4, 'a.png')],
    ['product cover', () => api.getProductCoverImageUrl(4)],
    ['order cover', () => api.getProjectCoverImageUrl(4)],
  ])('%s carries the media token', (_name, build) => {
    const url = build();
    expect(url).toContain('token=MEDIA');
    expect(url).not.toContain('CAMERA');
  });

  it('the camera keeps the camera token', () => {
    expect(api.getCameraSnapshotUrl(3)).toContain('token=CAMERA');
  });

});

describe('rewriteMediaSrcWithToken, by path', () => {
  it('stamps only what the predicate accepts', () => {
    const root = document.createElement('div');
    const [camera, thumb] = ['/api/v1/printers/3/camera/snapshot', '/api/v1/archives/5/thumbnail'].map((src) => {
      const img = document.createElement('img');
      img.setAttribute('src', src);
      root.appendChild(img);
      return img;
    });

    rewriteMediaSrcWithToken(root, 'CAMERA', isCameraMediaPath);
    rewriteMediaSrcWithToken(root, 'MEDIA', (src) => !isCameraMediaPath(src));

    expect(camera.getAttribute('src')).toBe('/api/v1/printers/3/camera/snapshot?token=CAMERA');
    expect(thumb.getAttribute('src')).toBe('/api/v1/archives/5/thumbnail?token=MEDIA');
  });

  // A new token rewrote every picture on the page, so the browser downloaded all of them again (the token is
  // part of the address, so its cache did not help): a page of hundreds every 50 minutes, and after each refresh.
  it('leaves a picture that has already loaded on the token it loaded with', () => {
    const root = document.createElement('div');
    const [shown, pending] = ['/api/v1/archives/5/thumbnail?token=OLD', '/api/v1/archives/6/thumbnail?token=OLD'].map(
      (src) => {
        const img = document.createElement('img');
        img.setAttribute('src', src);
        root.appendChild(img);
        return img;
      },
    );
    Object.defineProperty(shown, 'complete', { value: true });
    Object.defineProperty(shown, 'naturalWidth', { value: 64 });

    expect(rewriteMediaSrcWithToken(root, 'NEW')).toBe(1);

    expect(shown.getAttribute('src')).toBe('/api/v1/archives/5/thumbnail?token=OLD');
    expect(pending.getAttribute('src')).toBe('/api/v1/archives/6/thumbnail?token=NEW');
  });
});

describe('useStreamTokenSync', () => {
  function wrapper({ children }: { children: ReactNode }) {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  }

  it('fetches a media token for a user who may not see the camera, and no camera token', async () => {
    auth.canViewCamera = false;
    const media = vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'MEDIA' });
    const camera = vi.spyOn(api, 'getCameraStreamToken').mockResolvedValue({ token: 'CAMERA' });

    renderHook(() => useStreamTokenSync(), { wrapper });

    await waitFor(() => expect(media).toHaveBeenCalled());
    expect(camera).not.toHaveBeenCalled();
    await waitFor(() => expect(api.getArchiveThumbnail(5)).toContain('token=MEDIA'));
  });

  it('fetches both for a user who may see the camera', async () => {
    auth.canViewCamera = true;
    const media = vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'MEDIA' });
    const camera = vi.spyOn(api, 'getCameraStreamToken').mockResolvedValue({ token: 'CAMERA' });

    renderHook(() => useStreamTokenSync(), { wrapper });

    await waitFor(() => expect(media).toHaveBeenCalled());
    await waitFor(() => expect(camera).toHaveBeenCalled());
  });

  it('stamps images already on the page with the token their path needs', async () => {
    auth.canViewCamera = true;
    vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'MEDIA' });
    vi.spyOn(api, 'getCameraStreamToken').mockResolvedValue({ token: 'CAMERA' });
    const thumb = document.createElement('img');
    thumb.setAttribute('src', '/api/v1/archives/5/thumbnail');
    const snap = document.createElement('img');
    snap.setAttribute('src', '/api/v1/printers/3/camera/snapshot');
    document.body.append(thumb, snap);

    try {
      renderHook(() => useStreamTokenSync(), { wrapper });
      await waitFor(() => expect(thumb.getAttribute('src')).toBe('/api/v1/archives/5/thumbnail?token=MEDIA'));
      await waitFor(() => expect(snap.getAttribute('src')).toBe('/api/v1/printers/3/camera/snapshot?token=CAMERA'));
    } finally {
      thumb.remove();
      snap.remove();
    }
  });

  // WS-13 E8-V01: a component that swaps a failed picture for a placeholder must know whether
  // this handler — which runs first, in the capture phase — already answered the failure with a
  // retry into the same <img>; the src it then reads is the retry's, not the one that failed.
  it('says which failed picture it answered with a retry, and only for that failure', async () => {
    auth.canViewCamera = false;
    vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'MEDIA' });
    renderHook(() => useStreamTokenSync(), { wrapper });
    await waitFor(() => expect(api.getArchiveThumbnail(5)).toContain('token=MEDIA'));
    const img = document.createElement('img');
    img.setAttribute('src', '/api/v1/archives/5/thumbnail');
    document.body.append(img);
    try {
      expect(mediaRetryStarted(img)).toBe(false);
      // Asked without its token: stamped — this failure is answered with a retry.
      img.dispatchEvent(new Event('error'));
      expect(img.getAttribute('src')).toBe('/api/v1/archives/5/thumbnail?token=MEDIA');
      expect(mediaRetryStarted(img)).toBe(true);
      // The retry failed too, with the current token: it is asked again later, into the same element.
      img.dispatchEvent(new Event('error'));
      expect(mediaRetryStarted(img)).toBe(true);
    } finally {
      img.remove();
    }
  });

  // On a small server (a NAS) a page of a few hundred thumbnails made the pictures' authority check late: the
  // pictures failed with 503 and the WebSocket closed. Each failure WITH the current token refreshed the token,
  // and a new token rewrote every picture on the page -- the next burst, every five seconds.
  describe('a picture that failed with the current token', () => {
    async function mounted(probeStatus: number) {
      auth.canViewCamera = false;
      const mint = vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'MEDIA' });
      const probe = vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(null, { status: probeStatus }));
      renderHook(() => useStreamTokenSync(), { wrapper });
      await waitFor(() => expect(api.getArchiveThumbnail(5)).toContain('token=MEDIA'));
      return { mint, probe };
    }

    function picture(id: number) {
      const img = document.createElement('img');
      img.setAttribute('src', `/api/v1/archives/${id}/thumbnail?token=MEDIA`);
      document.body.append(img);
      return img;
    }

    afterEach(() => {
      vi.useRealTimers();
      document.querySelectorAll('img').forEach((img) => img.remove());
    });

    it('is asked again later into the same element, and a busy server leaves the token alone', async () => {
      const { mint, probe } = await mounted(503);
      const img = picture(5);
      const reloads = vi.spyOn(HTMLImageElement.prototype, 'src', 'set');
      vi.useFakeTimers();

      img.dispatchEvent(new Event('error'));
      expect(mediaRetryStarted(img)).toBe(true);
      expect(reloads).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(MEDIA_RETRY_DELAYS_MS[0] * 1.5);

      expect(reloads).toHaveBeenCalledWith('/api/v1/archives/5/thumbnail?token=MEDIA');
      expect(img.getAttribute('src')).toBe('/api/v1/archives/5/thumbnail?token=MEDIA');
      expect(probe).toHaveBeenCalledTimes(1);
      expect(mint).toHaveBeenCalledTimes(1);
    });

    it('becomes its component’s failure after the last retry', async () => {
      await mounted(503);
      const img = picture(5);
      for (let attempt = 0; attempt < MEDIA_RETRY_DELAYS_MS.length; attempt += 1) {
        img.dispatchEvent(new Event('error'));
        expect(mediaRetryStarted(img)).toBe(true);
      }
      img.dispatchEvent(new Event('error'));
      expect(mediaRetryStarted(img)).toBe(false);
    });

    it('refreshes the token when the server refuses it', async () => {
      const { mint, probe } = await mounted(401);
      picture(5).dispatchEvent(new Event('error'));
      await waitFor(() => expect(mint).toHaveBeenCalledTimes(2));
      expect(probe).toHaveBeenCalledWith('/api/v1/archives/5/thumbnail?token=MEDIA', expect.anything());
    });

    it('asks the server about the token once for a page of failures', async () => {
      const { probe } = await mounted(503);
      for (const id of [5, 6, 7, 8]) picture(id).dispatchEvent(new Event('error'));
      expect(probe).toHaveBeenCalledTimes(1);
    });
  });
});
