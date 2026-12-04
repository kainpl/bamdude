/**
 * The catalog's picture and the app's ONE media-token recovery (WS-13 E8-V01, Codex review):
 * `useStreamTokenSync` — mounted as a sibling of the pages, as `App` does — stamps a token on a
 * picture asked without it, asks a picture that failed with the current token again later (a busy
 * server), and refreshes the token only when the server refuses it, rewriting every `<img>` still
 * loading. The thumb must leave its `<img>` there for that, swap in its placeholder only for a
 * failure nobody retries any more, and take it away again when a retry loads.
 * Every token here is a fake.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '../../utils';
import { api, setMediaToken } from '../../../api/client';
import { ProductThumb } from '../../../components/products/productRow/ProductThumb';
import { MEDIA_RETRY_DELAYS_MS, useStreamTokenSync } from '../../../hooks/useCameraStreamToken';

vi.mock('../../../contexts/AuthContext', async (original) => {
  const actual = await original<typeof import('../../../contexts/AuthContext')>();
  return { ...actual, useAuth: () => ({ user: { id: 42 }, hasPermission: () => false }) };
});

function Sync() {
  useStreamTokenSync();
  return null;
}

function Page({ id = 8 }: { id?: number }) {
  return (
    <>
      <Sync />
      <ProductThumb product={{ id, has_cover: true }} variant="table" />
    </>
  );
}

/** The server answers the token probe with *status*. */
function probeAnswers(status: number) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(null, { status }));
}

/** A failure the recovery retried until it gave up: the first one and every retry failed. */
function failForGood(img: HTMLElement) {
  for (let attempt = 0; attempt <= MEDIA_RETRY_DELAYS_MS.length; attempt += 1) fireEvent.error(img);
}

afterEach(() => {
  vi.restoreAllMocks();
  setMediaToken(null);
});

describe('ProductThumb under the shared media-token recovery', () => {
  it('keeps a bare cover the shared handler is retrying with its first token', () => {
    vi.spyOn(api, 'getMediaToken').mockImplementation(() => new Promise(() => {}));
    render(<Page />);
    const img = screen.getByTestId('product-cover');
    expect(img.getAttribute('src')).not.toContain('token=');
    // The token is there now, but this request had gone out without it.
    setMediaToken('fake-first');
    fireEvent.error(img);
    expect(img.getAttribute('src')).toContain('token=fake-first');
    expect(screen.queryByTestId('product-cover-placeholder')).not.toBeInTheDocument();
    expect(img).toBeInTheDocument();
    expect(img).toBeVisible();
  });

  it('retries the cover with the refreshed token after the server dropped the old one, and shows it when it loads', async () => {
    probeAnswers(401);
    let resolveFresh!: (value: { token: string }) => void;
    const mint = vi
      .spyOn(api, 'getMediaToken')
      .mockResolvedValueOnce({ token: 'fake-old' })
      .mockImplementationOnce(() => new Promise((resolve) => (resolveFresh = resolve)));
    render(<Page />);
    await waitFor(() => expect(screen.getByTestId('product-cover').getAttribute('src')).toContain('fake-old'));
    fireEvent.error(screen.getByTestId('product-cover'));
    // A retry is under way, so no placeholder; the server said the token is gone, so it is asked again.
    expect(screen.queryByTestId('product-cover-placeholder')).not.toBeInTheDocument();
    await waitFor(() => expect(mint).toHaveBeenCalledTimes(2));
    await act(async () => resolveFresh({ token: 'fake-fresh' }));
    const img = screen.getByTestId('product-cover');
    await waitFor(() => expect(img.getAttribute('src')).toContain('fake-fresh'));
    fireEvent.load(img);
    expect(screen.queryByTestId('product-cover-placeholder')).not.toBeInTheDocument();
    expect(img).toBeVisible();
  });

  it('shows the placeholder once a busy server failed every retry, and never refreshes the token for it', async () => {
    probeAnswers(503);
    const mint = vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'fake-same' });
    render(<Page />);
    await waitFor(() => expect(screen.getByTestId('product-cover').getAttribute('src')).toContain('fake-same'));
    const img = screen.getByTestId('product-cover');
    const asked = img.getAttribute('src');
    fireEvent.error(img);
    expect(screen.queryByTestId('product-cover-placeholder')).not.toBeInTheDocument();
    failForGood(img);
    expect(screen.getByTestId('product-cover-placeholder')).toBeInTheDocument();
    expect(img).not.toBeVisible();
    expect(img.getAttribute('src')).toBe(asked);
    await new Promise((r) => setTimeout(r, 50));
    expect(mint).toHaveBeenCalledTimes(1);
  });

  it('gives another product its own picture, not the last one’s failure', async () => {
    probeAnswers(503);
    vi.spyOn(api, 'getMediaToken').mockResolvedValue({ token: 'fake-same' });
    const { rerender } = render(<Page />);
    await waitFor(() => expect(screen.getByTestId('product-cover').getAttribute('src')).toContain('fake-same'));
    failForGood(screen.getByTestId('product-cover'));
    expect(screen.getByTestId('product-cover-placeholder')).toBeInTheDocument();
    rerender(<Page id={9} />);
    expect(screen.queryByTestId('product-cover-placeholder')).not.toBeInTheDocument();
    expect(screen.getByTestId('product-cover')).toBeVisible();
  });
});
