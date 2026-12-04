/**
 * A STEP file's view mesh, read under a bound (spec step-3d-viewer-mesh §8).
 *
 * The body is counted while it streams and cut off the moment it passes 84 + 50·max bytes, so a mesh the
 * server should never have answered cannot fill the browser's memory; it is copied into one buffer of the
 * declared size as it arrives (never kept as one object per chunk), and only a binary STL whose length is
 * exactly 84 + 50·N, with 1 ≤ N ≤ the bound from its header, is handed to the parser. A refused answer is read
 * only as far as a small error body goes. Ordinary library STL files are not read through here.
 */

/** The most triangles a view mesh may have — the server's own cap (`preview_protocol.CAD_TRIANGLES`). */
export const VIEW_MESH_MAX_TRIANGLES = 180_000;

const HEADER_BYTES = 84;
const FACET_BYTES = 50;
/** The most of a refused answer read for its closed code — an error body, never a proxy's page. */
const REFUSAL_BYTES = 16 * 1024;

export type BoundedStlCode = 'too_large' | 'malformed';

export class BoundedStlError extends Error {
  readonly code: BoundedStlCode;

  constructor(code: BoundedStlCode) {
    super(code === 'too_large' ? 'The view mesh is larger than its bound.' : 'The view mesh is not a binary STL.');
    this.name = 'BoundedStlError';
    this.code = code;
  }
}

/** Why the view mesh did not load: the answer's status with its closed code, 200 with the bound's code for a
 *  body the bound refused, or status 0 for anything else (no answer, a broken stream, a parser failure). */
export class ViewMeshLoadError extends Error {
  readonly status: number;
  readonly code: string | null;

  constructor(status: number, code: string | null) {
    super('The view mesh could not be loaded.');
    this.name = 'ViewMeshLoadError';
    this.status = status;
    this.code = code;
  }
}

function abortError(): DOMException {
  return new DOMException('The view mesh read was aborted.', 'AbortError');
}

function isAbort(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError';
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
  const header = new Uint8Array(HEADER_BYTES);
  let headerFill = 0;
  let mesh: Uint8Array | null = null; // allocated once, at the declared size, when the header is complete
  let total = 0;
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
      let offset = 0;
      if (mesh === null) {
        offset = Math.min(HEADER_BYTES - headerFill, value.byteLength);
        header.set(value.subarray(0, offset), headerFill);
        headerFill += offset;
        if (headerFill === HEADER_BYTES) {
          const declared = new DataView(header.buffer).getUint32(80, true);
          if (declared > maxTriangles) {
            stop();
            throw new BoundedStlError('too_large');
          }
          if (declared < 1) {
            stop();
            throw new BoundedStlError('malformed');
          }
          mesh = new Uint8Array(HEADER_BYTES + FACET_BYTES * declared);
          mesh.set(header, 0);
        }
      }
      if (mesh !== null && offset < value.byteLength) {
        if (total > mesh.byteLength) {
          stop();
          throw new BoundedStlError('malformed'); // longer than its header says
        }
        const rest = value.subarray(offset);
        mesh.set(rest, total - rest.byteLength);
      }
    }
  } finally {
    signal.removeEventListener('abort', stop);
  }
  if (mesh === null || total !== mesh.byteLength) throw new BoundedStlError('malformed');
  return mesh.buffer as ArrayBuffer;
}

/** The closed code of a refused answer (`{"detail": {"error": code}}`), read only up to `REFUSAL_BYTES`. */
async function refusalCode(response: Response, signal: AbortSignal): Promise<string | null> {
  const body = response.body;
  if (!body) return null;
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done || signal.aborted) break;
      total += value.byteLength;
      if (total > REFUSAL_BYTES) {
        reader.cancel().catch(() => {});
        return null;
      }
      chunks.push(value);
    }
  } catch {
    return null;
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    const detail = JSON.parse(new TextDecoder().decode(bytes))?.detail;
    return detail && typeof detail === 'object' && typeof detail.error === 'string' ? detail.error : null;
  } catch {
    return null;
  }
}

/** Fetch `url` and read it as a bounded view mesh. Every failure but an abort is a `ViewMeshLoadError`; an abort
 *  (the viewer closed, the file changed) is an AbortError and nothing else. */
export async function loadBoundedStl(
  url: string,
  headers: Record<string, string>,
  maxTriangles: number,
  signal: AbortSignal,
): Promise<ArrayBuffer> {
  let response: Response;
  try {
    response = await fetch(url, { headers, signal });
  } catch (error) {
    if (signal.aborted || isAbort(error)) throw abortError();
    throw new ViewMeshLoadError(0, null);
  }
  if (!response.ok) {
    const code = await refusalCode(response, signal);
    if (signal.aborted) throw abortError();
    throw new ViewMeshLoadError(response.status, code);
  }
  try {
    return await readBoundedStl(response, maxTriangles, signal);
  } catch (error) {
    if (signal.aborted || isAbort(error)) throw abortError();
    if (error instanceof BoundedStlError) throw new ViewMeshLoadError(200, error.code);
    throw new ViewMeshLoadError(0, null);
  }
}
