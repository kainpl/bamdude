// @vitest-environment node
/**
 * A STEP file's view mesh is read under a bound (spec step-3d-viewer-mesh §8): the body is counted while it
 * streams and cut off the moment it passes 84 + 50·max, and only a binary STL of exactly 84 + 50·N bytes with
 * N ≤ max reaches the parser.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  BoundedStlError,
  loadBoundedStl,
  readBoundedStl,
  VIEW_MESH_MAX_TRIANGLES,
  ViewMeshLoadError,
} from '../../utils/boundedStl';

function stl(triangles: number, declared = triangles): Uint8Array {
  const bytes = new Uint8Array(84 + 50 * triangles);
  new DataView(bytes.buffer).setUint32(80, declared, true);
  return bytes;
}

function responseOf(bytes: Uint8Array, chunk = 64): Response {
  let offset = 0;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      if (offset >= bytes.length) {
        controller.close();
        return;
      }
      controller.enqueue(bytes.slice(offset, offset + chunk));
      offset += chunk;
    },
  });
  return new Response(body);
}

describe('readBoundedStl', () => {
  it('keeps the production bound at 180 000 triangles', () => {
    expect(VIEW_MESH_MAX_TRIANGLES).toBe(180_000);
  });

  it('returns the body of exactly 84 + 50·N bytes with N within the bound', async () => {
    const bytes = stl(10);
    const buffer = await readBoundedStl(responseOf(bytes), 10, new AbortController().signal);
    expect(buffer.byteLength).toBe(84 + 50 * 10);
    expect(new Uint8Array(buffer)).toEqual(bytes);
  });

  it('cuts a body that keeps streaming past the bound before its end', async () => {
    const chunk = 100;
    let pulled = 0;
    const cancel = vi.fn();
    const header = stl(0, 10); // claims 10 triangles, then never ends
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        const piece = new Uint8Array(chunk);
        if (pulled === 0) piece.set(header.slice(0, 84));
        pulled += chunk;
        controller.enqueue(piece);
      },
      cancel,
    });
    const error = await readBoundedStl(new Response(body), 10, new AbortController().signal).catch((e) => e);
    expect(error).toBeInstanceOf(BoundedStlError);
    expect((error as BoundedStlError).code).toBe('too_large');
    expect(cancel).toHaveBeenCalled();
    expect(pulled).toBeLessThanOrEqual(84 + 50 * 10 + chunk * 2); // the limit, the chunk that crossed it, one queued
  });

  it('refuses a header that claims more triangles than the bound', async () => {
    const error = await readBoundedStl(responseOf(stl(2, 11)), 10, new AbortController().signal).catch((e) => e);
    expect(error).toBeInstanceOf(BoundedStlError);
    expect((error as BoundedStlError).code).toBe('too_large');
  });

  it('refuses a mesh of no triangles', async () => {
    const error = await readBoundedStl(responseOf(stl(0)), 10, new AbortController().signal).catch((e) => e);
    expect(error).toBeInstanceOf(BoundedStlError);
    expect((error as BoundedStlError).code).toBe('malformed');
  });

  it('reads a body that arrives one byte at a time', async () => {
    const bytes = stl(3);
    const buffer = await readBoundedStl(responseOf(bytes, 1), 10, new AbortController().signal);
    expect(new Uint8Array(buffer)).toEqual(bytes);
  });

  it('refuses a length that is not 84 + 50·N', async () => {
    const short = await readBoundedStl(responseOf(stl(3, 2)), 10, new AbortController().signal).catch((e) => e);
    expect((short as BoundedStlError).code).toBe('malformed');
    const headless = await readBoundedStl(responseOf(new Uint8Array(40)), 10, new AbortController().signal).catch(
      (e) => e,
    );
    expect((headless as BoundedStlError).code).toBe('malformed');
  });

  it('an abort ends the read with an AbortError', async () => {
    const controller = new AbortController();
    const body = new ReadableStream<Uint8Array>({
      start(stream) {
        stream.enqueue(stl(0, 10).slice(0, 84)); // then nothing more arrives
      },
    });
    const reading = readBoundedStl(new Response(body), 10, controller.signal);
    setTimeout(() => controller.abort(), 10);
    const error = await reading.catch((e) => e);
    expect(error).toBeInstanceOf(DOMException);
    expect((error as DOMException).name).toBe('AbortError');
  });

  it('an already aborted signal reads nothing', async () => {
    const controller = new AbortController();
    controller.abort();
    const error = await readBoundedStl(responseOf(stl(1)), 10, controller.signal).catch((e) => e);
    expect((error as DOMException).name).toBe('AbortError');
  });
});

describe('loadBoundedStl', () => {
  afterEach(() => vi.restoreAllMocks());

  function answer(response: Response | Error) {
    return vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      if (response instanceof Error) throw response;
      return response;
    });
  }

  async function failure(maxTriangles = 10): Promise<ViewMeshLoadError> {
    const error = await loadBoundedStl('/view-mesh', {}, maxTriangles, new AbortController().signal).catch((e) => e);
    expect(error).toBeInstanceOf(ViewMeshLoadError);
    return error as ViewMeshLoadError;
  }

  it('returns the mesh of a good answer', async () => {
    answer(responseOf(stl(2)));
    const buffer = await loadBoundedStl('/view-mesh', {}, 10, new AbortController().signal);
    expect(buffer.byteLength).toBe(84 + 50 * 2);
  });

  it('names the closed code of a refused answer', async () => {
    answer(new Response(JSON.stringify({ detail: { error: 'missing', message: 'x' } }), { status: 404 }));
    const error = await failure();
    expect([error.status, error.code]).toEqual([404, 'missing']);
  });

  it('reads only a small part of a refused answer', async () => {
    let pulled = 0;
    const body = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulled += 1024;
        controller.enqueue(new Uint8Array(1024).fill(32));
      },
    });
    answer(new Response(body, { status: 502 }));
    const error = await failure();
    expect([error.status, error.code]).toEqual([502, null]);
    expect(pulled).toBeLessThanOrEqual(16 * 1024 + 3 * 1024);
  });

  it('a request that never reached the server is a load failure', async () => {
    answer(new TypeError('Failed to fetch'));
    const error = await failure();
    expect([error.status, error.code]).toEqual([0, null]);
  });

  it('a body the bound refuses is a load failure with its code', async () => {
    answer(responseOf(stl(2, 11)));
    const error = await failure();
    expect([error.status, error.code]).toEqual([200, 'too_large']);
  });

  it('an abort is an AbortError, never a load failure', async () => {
    const controller = new AbortController();
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      controller.abort();
      throw new DOMException('aborted', 'AbortError');
    });
    const error = await loadBoundedStl('/view-mesh', {}, 10, controller.signal).catch((e) => e);
    expect(error).not.toBeInstanceOf(ViewMeshLoadError);
    expect((error as DOMException).name).toBe('AbortError');
  });
});
