/**
 * A STEP file's view mesh, read under a bound (spec step-3d-viewer-mesh §8).
 *
 * The body is counted while it streams and cut off the moment it passes 84 + 50·max bytes, so a mesh the
 * server should never have answered cannot fill the browser's memory; only a binary STL whose length is
 * exactly 84 + 50·N, with N from its header within the bound, is handed to the parser. Ordinary library STL
 * files are not read through here.
 */

/** The most triangles a view mesh may have — the server's own cap (`preview_protocol.CAD_TRIANGLES`). */
export const VIEW_MESH_MAX_TRIANGLES = 180_000;

const HEADER_BYTES = 84;
const FACET_BYTES = 50;

export type BoundedStlCode = 'too_large' | 'malformed';

export class BoundedStlError extends Error {
  readonly code: BoundedStlCode;

  constructor(code: BoundedStlCode) {
    super(code === 'too_large' ? 'The view mesh is larger than its bound.' : 'The view mesh is not a binary STL.');
    this.name = 'BoundedStlError';
    this.code = code;
  }
}

function abortError(): DOMException {
  return new DOMException('The view mesh read was aborted.', 'AbortError');
}

function concat(chunks: Uint8Array[], total: number): Uint8Array {
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

function declaredTriangles(bytes: Uint8Array): number {
  return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(80, true);
}

/** The body of `response` as a binary STL of at most `maxTriangles`; `signal` ends the read with an AbortError. */
export async function readBoundedStl(
  response: Response,
  maxTriangles: number,
  signal: AbortSignal,
): Promise<ArrayBuffer> {
  const limit = HEADER_BYTES + FACET_BYTES * maxTriangles;
  const body = response.body;
  if (signal.aborted) {
    await body?.cancel().catch(() => {});
    throw abortError();
  }
  if (!body) throw new BoundedStlError('malformed');
  const reader = body.getReader();
  const stop = () => {
    reader.cancel().catch(() => {});
  };
  signal.addEventListener('abort', stop, { once: true });
  const chunks: Uint8Array[] = [];
  let total = 0;
  let declared: number | null = null;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (signal.aborted) throw abortError();
      if (done) break;
      total += value.byteLength;
      if (total > limit) {
        stop();
        throw new BoundedStlError('too_large');
      }
      chunks.push(value);
      if (declared === null && total >= HEADER_BYTES) {
        declared = declaredTriangles(concat(chunks, total));
        if (declared > maxTriangles) {
          stop();
          throw new BoundedStlError('too_large');
        }
      }
    }
  } finally {
    signal.removeEventListener('abort', stop);
  }
  if (declared === null || total !== HEADER_BYTES + FACET_BYTES * declared) throw new BoundedStlError('malformed');
  return concat(chunks, total).buffer as ArrayBuffer;
}
