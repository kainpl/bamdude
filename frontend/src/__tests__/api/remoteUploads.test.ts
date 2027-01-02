/**
 * From afar Cloudflare refuses a request over 100 MB once all of it has been sent, and with a page of its own. So
 * every upload is measured before it goes – which holds only while every form is made in one place.
 */
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ApiError, REMOTE_UPLOAD_LIMIT, api } from '../../api/client';
import i18n from '../../i18n';
import { setFromAfar } from '../../utils/fromAfar';

const fileOf = (size: number, name = 'plate.3mf') =>
  Object.defineProperty(new File(['x'], name), 'size', { value: size });
const answer = vi.fn(async () => Response.json({}));

beforeEach(() => {
  vi.stubGlobal('fetch', answer);
});
afterEach(() => {
  setFromAfar(false);
  answer.mockClear();
  vi.unstubAllGlobals();
});

it('a form is made in one place only', () => {
  const src = resolve(__dirname, '../..');
  const made = readdirSync(src, { recursive: true, encoding: 'utf8' })
    .filter((name) => /\.tsx?$/.test(name) && !/(^|[\\/])__tests__[\\/]/.test(name))
    .flatMap((name) => (readFileSync(join(src, name), 'utf8').match(/new FormData\b/g) ?? []).map(() => name.replaceAll('\\', '/')));
  expect(made).toEqual(['api/client.ts']);
});

it('from afar a file over the limit is refused before it is sent', async () => {
  setFromAfar(true);
  const refusal = await api.uploadLibraryFile(fileOf(REMOTE_UPLOAD_LIMIT + 1)).catch((error: unknown) => error);
  expect(refusal).toBeInstanceOf(ApiError);
  expect(refusal).toMatchObject({ status: 413, code: 'remote_file_too_big', message: i18n.t('remote.fileTooBig') });
  expect(answer).not.toHaveBeenCalled();
});

it('from afar a file at the limit goes, and at home one of any size', async () => {
  setFromAfar(true);
  await api.uploadLibraryFile(fileOf(REMOTE_UPLOAD_LIMIT));
  setFromAfar(false);
  await api.uploadLibraryFile(fileOf(REMOTE_UPLOAD_LIMIT * 30));
  expect(answer).toHaveBeenCalledTimes(2);
});

it('a video, which goes as the body itself, is measured too', async () => {
  setFromAfar(true);
  const on = { onProgress: vi.fn(), signal: new AbortController().signal };
  await expect(api.drukarmyAddVideo(1, fileOf(REMOTE_UPLOAD_LIMIT + 1, 'a.mp4'), on)).rejects.toMatchObject({
    code: 'remote_file_too_big',
  });
});

it('the fields beside the file go with it, and the empty ones stay out', async () => {
  const sent = () => Object.fromEntries((answer.mock.lastCall as unknown as [string, { body: FormData }])[1].body);
  await api.importProduct(fileOf(1), 7);
  expect(sent()).toMatchObject({ folder_id: '7' });
  await api.importProduct(fileOf(1), null);
  expect(Object.keys(sent())).toEqual(['file']);
  await api.uploadDowntimePhoto(1, fileOf(1), '');
  expect(Object.keys(sent())).toEqual(['file']);
  await api.uploadProductAttachment(1, fileOf(1), 'docs' as never);
  expect(sent()).toMatchObject({ category: 'docs' });
  await api.importBackup(fileOf(1), 'receipt-1');
  expect(sent()).toMatchObject({ accept_calibration_residual: 'true', calibration_receipt: 'receipt-1' });
});
