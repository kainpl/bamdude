/**
 * A library upload or ZIP refused by the server reads as the server's sentence, in the language this browser
 * chose: both go through the shared multipart sender. A 503 of the stopped file service (`{error, message}`)
 * used to surface as «[object Object]».
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { api, ApiError } from '../../api/client';
import { setInterfaceLanguage } from '../../i18n/languages';

const SENTENCE =
  'The background file service is not running. Try again in a minute; if it still fails, restart BamDude – the Information page shows why.';

function answering(status: number, detail: unknown) {
  const seen: { url: string; init: RequestInit }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      seen.push({ url, init });
      return { ok: false, status, headers: new Headers(), json: async () => ({ detail }) } as unknown as Response;
    }),
  );
  return seen;
}

const file = () => new File(['x'], 'part.3mf');

afterEach(() => {
  vi.unstubAllGlobals();
  setInterfaceLanguage(null);
});

describe.each([
  ['uploadLibraryFile', () => api.uploadLibraryFile(file(), 4)],
  ['extractZipFile', () => api.extractZipFile(new File(['x'], 'set.zip'), 4, true, true)],
])('%s', (_name, send) => {
  it('a refusal with a code is its message and its code, never «[object Object]»', async () => {
    answering(503, { error: 'library_file_service_unavailable', message: SENTENCE });
    const error = await send().catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).message).toBe(SENTENCE);
    expect((error as ApiError).code).toBe('library_file_service_unavailable');
    expect((error as ApiError).status).toBe(503);
  });

  it('a plain sentence stays the sentence', async () => {
    answering(400, 'Only ZIP files are supported');
    const error = await send().catch((e: unknown) => e);
    expect((error as ApiError).message).toBe('Only ZIP files are supported');
  });

  it('names the language this browser chose, so the server answers in it', async () => {
    setInterfaceLanguage('uk');
    const seen = answering(503, { error: 'library_file_service_unavailable', message: SENTENCE });
    await send().catch(() => undefined);
    expect(new Headers(seen[0].init.headers).get('X-BamDude-Language')).toBe('uk');
  });
});

it('keeps each door on its own route and parameters', async () => {
  const seen = answering(400, 'x');
  await api.uploadLibraryFile(file(), 4, false).catch(() => undefined);
  await api.extractZipFile(new File(['x'], 'set.zip'), 4, false, true, false).catch(() => undefined);
  expect(seen.map(({ url }) => url)).toEqual([
    '/api/v1/library/files?folder_id=4&generate_stl_thumbnails=false',
    '/api/v1/library/files/extract-zip?folder_id=4&preserve_structure=false&create_folder_from_zip=true&generate_stl_thumbnails=false',
  ]);
  expect(seen.every(({ init }) => init.method === 'POST' && init.body instanceof FormData)).toBe(true);
});
