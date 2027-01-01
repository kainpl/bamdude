/** A video of a PrintArmy order goes as the body itself, with its percent: the one request made by XMLHttpRequest. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, ApiError, setAuthToken } from '../../api/client';

class Sent {
  static all: Sent[] = [];
  upload: { onprogress?: (event: Partial<ProgressEvent>) => void } = {};
  headers: Record<string, string> = {};
  status = 0;
  responseText = '';
  withCredentials = false;
  url = '';
  method = '';
  body: unknown;
  aborted = false;
  onload?: () => void;
  onerror?: () => void;
  onabort?: () => void;
  open(method: string, url: string) { Object.assign(this, { method, url }); }
  setRequestHeader(name: string, value: string) { this.headers[name] = value; }
  getAllResponseHeaders() { return ''; }
  getResponseHeader() { return null; }
  send(body: unknown) { this.body = body; Sent.all.push(this); }
  abort() { this.aborted = true; this.onabort?.(); }
  answer(status: number, body: unknown) {
    Object.assign(this, { status, responseText: typeof body === 'string' ? body : JSON.stringify(body) });
    this.onload?.();
  }
}

const file = new File(['film'], 'комплект 1.mov', { type: 'video/quicktime' });
const add = (over: Partial<Parameters<typeof api.drukarmyAddVideo>[2]> = {}) =>
  api.drukarmyAddVideo(12, file, { onProgress: vi.fn(), signal: new AbortController().signal, ...over });
const sent = async (count = 1) => {
  await vi.waitFor(() => expect(Sent.all).toHaveLength(count));
  return Sent.all[count - 1];
};

beforeEach(() => {
  Sent.all = [];
  vi.stubGlobal('XMLHttpRequest', Sent);
  setAuthToken('a-token');
});
afterEach(() => vi.unstubAllGlobals());

describe('drukarmyAddVideo', () => {
  it('sends the file itself with the headers of every request, and says how much has gone', async () => {
    const onProgress = vi.fn();
    const answer = add({ onProgress });
    const request = await sent();
    expect([request.method, request.url]).toEqual(['POST', `/api/v1/drukarmy/orders/12/videos?name=${encodeURIComponent('комплект 1.mov')}`.replace(/%20/g, '+')]);
    expect(request.body).toBe(file);
    expect(request.withCredentials).toBe(true);
    expect(request.headers).toMatchObject({ Authorization: 'Bearer a-token', 'Content-Type': 'application/octet-stream' });
    expect(request.headers['X-Client-Timezone']).toBeTruthy();
    request.upload.onprogress!({ lengthComputable: true, loaded: 399, total: 1000 });
    expect(onProgress).toHaveBeenLastCalledWith(39);
    request.answer(201, { id: 7 });
    expect(await answer).toEqual({ id: 7 });
  });

  it('refuses in the words of the server, with its code', async () => {
    const answer = add();
    (await sent()).answer(413, { detail: { error: 'drukarmy_video_large', message: 'A video may be at most 500 MB' } });
    const error = await answer.catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ message: 'A video may be at most 500 MB', status: 413, code: 'drukarmy_video_large' });
  });

  it('says that the connection broke as every request does', async () => {
    const answer = add();
    (await sent()).onerror!();
    await expect(answer).rejects.toBeInstanceOf(TypeError);
  });

  it('is cut off when it is stopped', async () => {
    const stop = new AbortController();
    const answer = add({ signal: stop.signal });
    const request = await sent();
    stop.abort();
    await expect(answer).rejects.toMatchObject({ name: 'AbortError' });
    expect(request.aborted).toBe(true);
    await expect(add({ signal: stop.signal })).rejects.toMatchObject({ name: 'AbortError' });
    expect(Sent.all).toHaveLength(1);
  });

  it('goes once more with a new token when the old one is over', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ access_token: 'new-token', expires_in: 900 }), { status: 200, headers: { 'Content-Type': 'application/json' } })));
    const answer = add();
    (await sent()).answer(401, { detail: 'Token has expired' });
    const again = await sent(2);
    expect(again.headers.Authorization).toBe('Bearer new-token');
    again.answer(201, { id: 7 });
    expect(await answer).toEqual({ id: 7 });
  });
});
