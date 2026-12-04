// @vitest-environment node
/**
 * A STEP file's view mesh is read under a bound (spec step-3d-viewer-mesh §8): the body is counted while it
 * streams and cut off the moment it passes 84 + 50·max, and only a binary STL of exactly 84 + 50·N bytes with
 * N ≤ max reaches the parser.
 */
import { describe, expect, it, vi } from 'vitest';

import { BoundedStlError, readBoundedStl, VIEW_MESH_MAX_TRIANGLES } from '../../utils/boundedStl';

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
