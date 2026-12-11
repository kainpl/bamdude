/**
 * Tests for the API client auth token handling.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { setAuthToken, getAuthToken, api, supportApi } from '../../api/client';
import { farmReadBudget } from '../../api/farmReadBudget';

// Mock localStorage
const localStorageMock = {
  store: {} as Record<string, string>,
  getItem: vi.fn((key: string) => localStorageMock.store[key] || null),
  setItem: vi.fn((key: string, value: string) => {
    localStorageMock.store[key] = value;
  }),
  removeItem: vi.fn((key: string) => {
    delete localStorageMock.store[key];
  }),
  clear: vi.fn(() => {
    localStorageMock.store = {};
  }),
};

Object.defineProperty(window, 'localStorage', {
  value: localStorageMock,
});

// Create MSW server
const server = setupServer();

beforeAll(() => server.listen({ onUnhandledRequest: 'bypass' }));
afterEach(() => {
  server.resetHandlers();
  localStorageMock.clear();
  setAuthToken(null);
});
afterAll(() => server.close());

describe('Log file downloads', () => {
  it.each([
    ['bamdude.log', '/api/v1/support/logs/download'],
    ['bamdude-2026-09-12.log', '/api/v1/support/log-archives/bamdude-2026-09-12.log/download'],
  ])('downloads %s through its authenticated endpoint', async (filename, path) => {
    let authorization: string | null = null;
    let savedFilename = '';
    const originalCreate = window.URL.createObjectURL;
    const originalRevoke = window.URL.revokeObjectURL;
    window.URL.createObjectURL = vi.fn(() => 'blob:log');
    window.URL.revokeObjectURL = vi.fn();
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      savedFilename = this.download;
    });
    server.use(http.get(path, ({ request }) => {
      authorization = request.headers.get('Authorization');
      return HttpResponse.text('current log contents');
    }));
    try {
      setAuthToken('log-reader-token');
      await supportApi.downloadLogArchive(filename);
      expect(authorization).toBe('Bearer log-reader-token');
      expect(savedFilename).toBe(filename);
      expect(window.URL.revokeObjectURL).toHaveBeenCalledWith('blob:log');
    } finally {
      window.URL.createObjectURL = originalCreate;
      window.URL.revokeObjectURL = originalRevoke;
      click.mockRestore();
    }
  });
});

describe('Auth Token Management', () => {
  it('setAuthToken stores token in localStorage', () => {
    setAuthToken('test-token-123');
    expect(localStorageMock.setItem).toHaveBeenCalledWith('auth_token', 'test-token-123');
    expect(getAuthToken()).toBe('test-token-123');
  });

  it('setAuthToken removes token from localStorage when null', () => {
    setAuthToken('test-token-123');
    setAuthToken(null);
    expect(localStorageMock.removeItem).toHaveBeenCalledWith('auth_token');
    expect(getAuthToken()).toBeNull();
  });
});

describe('API Client Auth Header', () => {
  it('includes Authorization header when token is set', async () => {
    let capturedHeaders: Headers | null = null;

    server.use(
      http.get('/api/v1/settings/spoolman', ({ request }) => {
        capturedHeaders = request.headers;
        return HttpResponse.json({
          spoolman_enabled: 'false',
          spoolman_url: '',
          spoolman_sync_mode: 'auto',
        });
      })
    );

    setAuthToken('test-jwt-token');
    await api.getSpoolmanSettings();

    expect(capturedHeaders).not.toBeNull();
    expect(capturedHeaders!.get('Authorization')).toBe('Bearer test-jwt-token');
  });

  it('does not include Authorization header when token is not set', async () => {
    let capturedHeaders: Headers | null = null;

    server.use(
      http.get('/api/v1/settings/spoolman', ({ request }) => {
        capturedHeaders = request.headers;
        return HttpResponse.json({
          spoolman_enabled: 'false',
          spoolman_url: '',
          spoolman_sync_mode: 'auto',
        });
      })
    );

    setAuthToken(null);
    await api.getSpoolmanSettings();

    expect(capturedHeaders).not.toBeNull();
    expect(capturedHeaders!.get('Authorization')).toBeNull();
  });

  it('clears token on 401 with invalid token message', async () => {
    server.use(
      http.post('/api/v1/auth/refresh', () => HttpResponse.json({ detail: 'expired' }, { status: 401 })),
      http.get('/api/v1/settings/spoolman', () => {
        return HttpResponse.json(
          { detail: 'Could not validate credentials' },
          { status: 401 }
        );
      })
    );

    setAuthToken('expired-token');
    expect(getAuthToken()).toBe('expired-token');

    try {
      await api.getSpoolmanSettings();
    } catch {
      // Expected to throw
    }

    expect(getAuthToken()).toBeNull();
    expect(localStorageMock.removeItem).toHaveBeenCalledWith('auth_token');
  });

  it('does not clear token on 401 with generic auth error', async () => {
    server.use(
      http.get('/api/v1/settings/spoolman', () => {
        return HttpResponse.json(
          { detail: 'Authentication required' },
          { status: 401 }
        );
      })
    );

    setAuthToken('valid-token');
    expect(getAuthToken()).toBe('valid-token');

    try {
      await api.getSpoolmanSettings();
    } catch {
      // Expected to throw
    }

    // Token should NOT be cleared for generic auth errors (might be timing issue)
    expect(getAuthToken()).toBe('valid-token');
  });
});

describe('Slicer download URLs', () => {
  // The slicer picks its loader from the URL's last name, not from the bytes.
  it('keeps an STL or STEP extension instead of adding .3mf (upstream #3849)', () => {
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'bracket.stl', 'stl')).toBe(
      '/api/v1/library/files/12/dl/token-abc/bracket.stl'
    );
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'Housing.STEP', 'step')).toBe(
      '/api/v1/library/files/12/dl/token-abc/Housing.STEP'
    );
    // Without a type, a name the slicer can already read is left alone.
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'bracket.stl')).toBe(
      '/api/v1/library/files/12/dl/token-abc/bracket.stl'
    );
  });

  it("gives a display name without an extension the file's own type (upstream #3849)", () => {
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'Bracket v2', 'stl')).toBe(
      '/api/v1/library/files/12/dl/token-abc/Bracket%20v2.stl'
    );
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'Statue', '3mf')).toBe(
      '/api/v1/library/files/12/dl/token-abc/Statue.3mf'
    );
    // No type and no extension: a 3MF, as before (upstream #1413).
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'Statue')).toBe(
      '/api/v1/library/files/12/dl/token-abc/Statue.3mf'
    );
  });

  it('still strips path and fragment characters from the name', () => {
    expect(api.getLibrarySlicerDownloadUrl(12, 'token-abc', 'folder/model?bad#name', 'stl')).toBe(
      '/api/v1/library/files/12/dl/token-abc/folder_model_bad_name.stl'
    );
  });

  it("hands an archive over as a 3MF, whatever its print name ends in", () => {
    // An archive's file is always the printed 3MF; a print named after its
    // STL must not reach the slicer as one.
    expect(api.getArchiveSlicerDownloadUrl(7, 'token-abc', 'bracket.stl')).toBe(
      '/api/v1/archives/7/dl/token-abc/bracket.stl.3mf'
    );
    expect(api.getArchiveSlicerDownloadUrl(7, 'token-abc', 'Benchy.3mf')).toBe(
      '/api/v1/archives/7/dl/token-abc/Benchy.3mf'
    );
  });
});

describe('FormData requests include auth header', () => {
  it('uploadProjectAttachment includes Authorization header', async () => {
    // Mock fetch directly for FormData requests (MSW can be flaky with
    // multipart in some environments).
    const originalFetch = global.fetch;
    let capturedHeaders: Headers | null = null;

    global.fetch = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.includes('/projects/1/attachments')) {
        capturedHeaders = new Headers(init?.headers);
        return Promise.resolve(
          new Response(
            JSON.stringify({ status: 'ok', filename: 'a.pdf', original_name: 'a.pdf', attachments: [] }),
            { status: 200 },
          ),
        );
      }
      return originalFetch(url, init);
    });

    try {
      setAuthToken('test-token');
      const file = new File(['test content'], 'a.pdf', { type: 'application/pdf' });
      await api.uploadProjectAttachment(1, file);

      expect(capturedHeaders).not.toBeNull();
      expect(capturedHeaders!.get('Authorization')).toBe('Bearer test-token');
    } finally {
      global.fetch = originalFetch;
    }
  });

  it('sendForm sends the client timezone, exactly as request() does', async () => {
    // "Every request carries it" is the only version of this rule that cannot
    // be forgotten on the next new endpoint — and a multipart call is a call
    // like any other: an import answers with dated notes, an upload's response
    // carries `uploaded_at`. `request()` has sent the header from the start;
    // `sendForm` was the one door it was missing.
    const originalFetch = global.fetch;
    let capturedHeaders: Headers | null = null;

    global.fetch = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (url.includes('/products/7/attachments')) {
        capturedHeaders = new Headers(init?.headers);
        return Promise.resolve(new Response(JSON.stringify({}), { status: 200 }));
      }
      return originalFetch(url, init);
    });

    try {
      const file = new File(['x'], 'bom.csv', { type: 'text/csv' });
      await api.uploadProductAttachment(7, file, 'bom_docs');

      expect(capturedHeaders).not.toBeNull();
      // The zone is whatever the runtime reports; the point is that it is sent
      // and that it matches what `request()` would have sent.
      expect(capturedHeaders!.get('X-Client-Timezone')).toBe(
        Intl.DateTimeFormat().resolvedOptions().timeZone || null,
      );
      // The browser owns `Content-Type` for multipart — it carries the boundary.
      expect(capturedHeaders!.get('Content-Type')).toBeNull();
    } finally {
      global.fetch = originalFetch;
    }
  });

  it('a blob download includes the Authorization header', async () => {
    // The blob paths build their own `fetch` rather than going through
    // `request()`, so the header is attached by hand in each one — which is
    // exactly the thing that can be forgotten. jsdom has no object-URL
    // implementation, so the download's anchor plumbing is stubbed.
    let capturedHeaders: Headers | null = null;
    const createObjectURL = vi.fn(() => 'blob:stub');
    const revokeObjectURL = vi.fn();
    const originalCreate = window.URL.createObjectURL;
    const originalRevoke = window.URL.revokeObjectURL;
    window.URL.createObjectURL = createObjectURL;
    window.URL.revokeObjectURL = revokeObjectURL;
    // jsdom answers a real anchor click with "Not implemented: navigation".
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    server.use(
      http.get('/api/v1/library/files/:fileId/download', ({ request }) => {
        capturedHeaders = request.headers;
        return new HttpResponse(new Uint8Array([0x50, 0x4b, 0x03, 0x04]), {
          status: 200,
          headers: {
            'Content-Type': 'application/zip',
            'Content-Disposition': 'attachment; filename="file.3mf"',
          },
        });
      }),
    );

    try {
      setAuthToken('test-token');
      await api.downloadLibraryFile(1);

      expect(capturedHeaders).not.toBeNull();
      expect(capturedHeaders!.get('Authorization')).toBe('Bearer test-token');
    } finally {
      window.URL.createObjectURL = originalCreate;
      window.URL.revokeObjectURL = originalRevoke;
      click.mockRestore();
    }
  });
});

/**
 * ⚠️ A multipart upload recovers from an expired access token exactly like a
 * JSON call does.
 *
 * `sendForm()` cannot go through `request()` — `request()` sets
 * `Content-Type: application/json` on every call, which would replace the
 * boundary header the browser writes for a `FormData` body and turn a perfectly
 * good file into a 422. What it CAN share is everything else, and for one
 * release it shared none of it: an upload started on a tab idle past the access
 * token's hour died with a bare "Not authenticated" and lost the file the
 * operator had picked, while every JSON call beside it refreshed and retried.
 *
 * The `FormData` survives the retry because `fetch` serialises it per call — it
 * is not a consumed stream.
 */
/**
 * ⚠️ **The export's filename is the operator's, and operators do not type
 * ASCII.** A product called «Лампа» exports as `Лампа_<date>.zip`; the server
 * sends that in `filename*=UTF-8''…` and a transliterated `filename=` beside
 * it for clients that cannot read the first. Reading the ASCII half first would
 * silently save every non-Latin product under the fallback name, which looks
 * like nothing went wrong.
 *
 * Both halves of the blob pair are spied on: a `createObjectURL` without its
 * `revokeObjectURL` leaks the whole archive for as long as the tab lives.
 */
describe('downloadProductExport', () => {
  /** jsdom has no object-URL implementation and answers a real anchor click
   *  with "Not implemented: navigation", so the saving plumbing is stubbed and
   *  the anchor is read at the moment it is clicked. */
  function stubSaving() {
    const created: Blob[] = [];
    const revoked: string[] = [];
    const downloads: string[] = [];
    const originalCreate = window.URL.createObjectURL;
    const originalRevoke = window.URL.revokeObjectURL;
    window.URL.createObjectURL = vi.fn((blob: Blob) => {
      created.push(blob);
      return 'blob:export-stub';
    }) as unknown as typeof window.URL.createObjectURL;
    window.URL.revokeObjectURL = vi.fn((url: string) => {
      revoked.push(url);
    }) as unknown as typeof window.URL.revokeObjectURL;
    const click = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloads.push(this.download);
      });
    return {
      created,
      revoked,
      downloads,
      restore: () => {
        window.URL.createObjectURL = originalCreate;
        window.URL.revokeObjectURL = originalRevoke;
        click.mockRestore();
      },
    };
  }

  const answerWith = (disposition: string) =>
    server.use(
      http.get('/api/v1/products/:productId/export', () =>
        new HttpResponse(new Uint8Array([0x50, 0x4b, 0x03, 0x04]), {
          status: 200,
          headers: { 'Content-Type': 'application/zip', 'Content-Disposition': disposition },
        }),
      ),
    );

  it('saves under the UTF-8 name, not the ASCII fallback beside it', async () => {
    const saving = stubSaving();
    answerWith(
      'attachment; filename="fallback.zip"; ' +
        "filename*=UTF-8''%D0%9B%D0%B0%D0%BC%D0%BF%D0%B0_2026-09-04.zip",
    );

    try {
      setAuthToken('test-token');
      await api.downloadProductExport(9);

      expect(saving.downloads).toEqual(['Лампа_2026-09-04.zip']);
      expect(saving.created).toHaveLength(1);
      expect(saving.revoked).toEqual(['blob:export-stub']);
    } finally {
      saving.restore();
    }
  });

  it('falls back to the plain filename when that is all the server sent', async () => {
    const saving = stubSaving();
    answerWith('attachment; filename="plain.zip"');

    try {
      setAuthToken('test-token');
      await api.downloadProductExport(9);

      expect(saving.downloads).toEqual(['plain.zip']);
    } finally {
      saving.restore();
    }
  });

  it('throws an ApiError on a refusal instead of saving the error body', async () => {
    const saving = stubSaving();
    server.use(
      http.get('/api/v1/products/:productId/export', () =>
        HttpResponse.json({ detail: 'Not permitted' }, { status: 403 }),
      ),
    );

    try {
      setAuthToken('test-token');
      await expect(api.downloadProductExport(9)).rejects.toMatchObject({
        name: 'ApiError',
        status: 403,
        message: 'Not permitted',
      });
      expect(saving.created).toHaveLength(0);
      expect(saving.downloads).toEqual([]);
    } finally {
      saving.restore();
    }
  });
});

describe('sendForm recovers from an expired access token', () => {
  it('refreshes once and re-sends the multipart body', async () => {
    const originalFetch = global.fetch;
    const seen: string[] = [];
    let refreshes = 0;

    global.fetch = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      const href = String(url);
      if (href.includes('/auth/refresh')) {
        refreshes += 1;
        return Promise.resolve(
          new Response(JSON.stringify({ access_token: 'fresh-token' }), { status: 200 }),
        );
      }
      if (href.includes('/products/import')) {
        seen.push(new Headers(init?.headers).get('Authorization') ?? '');
        if (seen.length === 1) {
          return Promise.resolve(
            new Response(JSON.stringify({ detail: 'Could not validate credentials' }), { status: 401 }),
          );
        }
        // The retry must still carry the body, not an empty request.
        expect(init?.body).toBeInstanceOf(FormData);
        return Promise.resolve(
          new Response(JSON.stringify({ product: { id: 3 }, warnings: [] }), { status: 200 }),
        );
      }
      return originalFetch(url, init);
    });

    try {
      setAuthToken('stale-token');
      const result = await api.importProduct(new File(['PK'], 'p.zip'), null);

      expect(refreshes).toBe(1);
      expect(seen).toEqual(['Bearer stale-token', 'Bearer fresh-token']);
      expect(result.product.id).toBe(3);
    } finally {
      global.fetch = originalFetch;
    }
  });

  it('throws an ApiError a caller can branch on, not a bare Error', async () => {
    const originalFetch = global.fetch;
    global.fetch = vi.fn().mockImplementation((url: string, init?: RequestInit) => {
      if (String(url).includes('/products/import')) {
        return Promise.resolve(
          new Response(JSON.stringify({ detail: 'An import may be at most 1 bytes' }), { status: 413 }),
        );
      }
      return originalFetch(url, init);
    });

    try {
      setAuthToken('test-token');
      await expect(api.importProduct(new File(['PK'], 'p.zip'), null)).rejects.toMatchObject({
        name: 'ApiError',
        status: 413,
        message: 'An import may be at most 1 bytes',
      });
    } finally {
      global.fetch = originalFetch;
    }
  });
});

describe('Background read error metadata', () => {
  it('preserves Retry-After for the single TanStack retry policy', async () => {
    server.use(http.get('/api/v1/queue/summary', () =>
      HttpResponse.json({ detail: 'busy' }, { status: 429, headers: { 'Retry-After': '7' } })));
    await expect(api.getQueueSummary()).rejects.toMatchObject({ status: 429, retryAfterMs: 7000 });
  });
});

describe('abortable queue reads', () => {
  it('sends a failing queue command once, outside the background read budget', async () => {
    let deletes = 0;
    server.use(http.delete('/api/v1/queue/:id', () => {
      deletes += 1;
      return HttpResponse.json({ detail: 'busy' }, { status: 503 });
    }));
    const started = farmReadBudget.snapshot().started;
    await expect(api.removeFromQueue(5)).rejects.toMatchObject({ status: 503 });
    expect(deletes).toBe(1);
    expect(farmReadBudget.snapshot().started).toBe(started);
  });

  it('does not fetch a read whose caller was already cancelled', async () => {
    const originalFetch = global.fetch;
    const fetchSpy = vi.fn();
    global.fetch = fetchSpy;
    try {
      const controller = new AbortController();
      controller.abort();
      await expect(api.getQueueSummary({ signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' });
      expect(fetchSpy).not.toHaveBeenCalled();
    } finally {
      global.fetch = originalFetch;
    }
  });

  it('does not retry after a shared auth refresh if its own read was cancelled', async () => {
    const originalFetch = global.fetch;
    let finishRefresh!: (response: Response) => void;
    const refreshResponse = new Promise<Response>(resolve => { finishRefresh = resolve; });
    let reads = 0;
    let refreshes = 0;
    global.fetch = vi.fn().mockImplementation((url: string) => {
      if (String(url).includes('/auth/refresh')) {
        refreshes++;
        return refreshResponse;
      }
      if (String(url).includes('/queue/summary')) {
        reads++;
        return Promise.resolve(new Response(JSON.stringify({ detail: 'Could not validate credentials' }), { status: 401 }));
      }
      return originalFetch(url);
    });
    try {
      setAuthToken('stale-token');
      const controller = new AbortController();
      const result = api.getQueueSummary({ signal: controller.signal });
      for (let i = 0; i < 20 && refreshes === 0; i++) await Promise.resolve();
      expect(refreshes).toBe(1);
      controller.abort();
      finishRefresh(new Response(JSON.stringify({ access_token: 'fresh-token' }), { status: 200 }));
      await expect(result).rejects.toMatchObject({ name: 'AbortError' });
      expect(reads).toBe(1);
    } finally {
      global.fetch = originalFetch;
    }
  });
});

describe('getLibraryFilesPaged (task 2, 2026-08-29 server-driven-lists)', () => {
  const emptyPage = { items: [], meta: { total: 0, current_page: 1, per_page: 50, last_page: 1 } };

  it('always sends `page` even with no params – the compat switch for the envelope', async () => {
    let query: URLSearchParams | null = null;
    server.use(
      http.get('/api/v1/library/files', ({ request }) => {
        query = new URL(request.url).searchParams;
        return HttpResponse.json(emptyPage);
      }),
    );

    await api.getLibraryFilesPaged();

    expect(query!.get('page')).toBe('1');
    // None of the optional filters are sent when omitted.
    expect(query!.has('folder_id')).toBe(false);
    expect(query!.has('q')).toBe(false);
    expect(query!.has('file_type')).toBe(false);
    expect(query!.has('unprinted_only')).toBe(false);
    expect(query!.has('username')).toBe(false);
    expect(query!.has('sort_by')).toBe(false);
    expect(query!.has('recursive')).toBe(false);
    expect(query!.getAll('tag_ids')).toEqual([]);
  });

  it('sends every filter, the sort and the page', async () => {
    let query: URLSearchParams | null = null;
    server.use(
      http.get('/api/v1/library/files', ({ request }) => {
        query = new URL(request.url).searchParams;
        return HttpResponse.json(emptyPage);
      }),
    );

    await api.getLibraryFilesPaged({
      folder_id: 7,
      product_id: 3,
      include_root: false,
      scope: 'external',
      tag_ids: [1, 2],
      recursive: true,
      folder_scope: true,
      q: 'benchy',
      file_type: 'gcode',
      unprinted_only: true,
      username: 'alice',
      sort_by: 'date_desc',
      page: 2,
      per_page: 25,
    });

    expect(query!.get('folder_id')).toBe('7');
    // `product_id`, the filter the route actually reads — `project_id` was
    // sent for months and dropped on the floor server-side.
    expect(query!.get('product_id')).toBe('3');
    expect(query!.has('project_id')).toBe(false);
    expect(query!.get('include_root')).toBe('false');
    expect(query!.get('external_only')).toBe('true');
    expect(query!.has('internal_only')).toBe(false);
    expect(query!.getAll('tag_ids')).toEqual(['1', '2']);
    expect(query!.get('recursive')).toBe('true');
    expect(query!.get('folder_scope')).toBe('true');
    expect(query!.get('q')).toBe('benchy');
    expect(query!.get('file_type')).toBe('gcode');
    expect(query!.get('unprinted_only')).toBe('true');
    expect(query!.get('username')).toBe('alice');
    expect(query!.get('sort_by')).toBe('date_desc');
    expect(query!.get('page')).toBe('2');
    expect(query!.get('per_page')).toBe('25');
  });

  it('maps scope=internal to internal_only, not external_only', async () => {
    let query: URLSearchParams | null = null;
    server.use(
      http.get('/api/v1/library/files', ({ request }) => {
        query = new URL(request.url).searchParams;
        return HttpResponse.json(emptyPage);
      }),
    );

    await api.getLibraryFilesPaged({ scope: 'internal' });

    expect(query!.get('internal_only')).toBe('true');
    expect(query!.has('external_only')).toBe(false);
  });

  it('sends `all=true` and omits `per_page`, but still sends `page`', async () => {
    let query: URLSearchParams | null = null;
    server.use(
      http.get('/api/v1/library/files', ({ request }) => {
        query = new URL(request.url).searchParams;
        return HttpResponse.json(emptyPage);
      }),
    );

    await api.getLibraryFilesPaged({ all: true, per_page: 25, page: 3 });

    expect(query!.get('all')).toBe('true');
    expect(query!.has('per_page')).toBe(false);
    // ⚠️ Backend reads `page is not None` as the paginate switch even under
    // `all` (offset/limit come from the `all` branch instead) — dropping this
    // would silently fall back to the legacy flat-array response.
    expect(query!.get('page')).toBe('3');
  });

  it('returns the {items, meta} envelope untouched', async () => {
    const page = {
      items: [{ id: 1, filename: 'benchy.3mf' }],
      meta: { total: 1, current_page: 1, per_page: 50, last_page: 1 },
    };
    server.use(http.get('/api/v1/library/files', () => HttpResponse.json(page)));

    const result = await api.getLibraryFilesPaged({ page: 1 });

    expect(result).toEqual(page);
  });
});

describe('rebalanceAutoQueueItems (spec 2026-09-10)', () => {
  /**
   * The `×N` action sends every copy of a collapsed run, and the origin
   * scenario of the feature is «150 штук кидаємо в чергу» — well past the
   * endpoint's 64-id cap. One request would 422 and the operator would see a
   * raw validation error instead of a move.
   */
  it('chunks the ids by the server cap and merges the answers into one result', async () => {
    const sizes: number[] = [];
    server.use(
      http.post('/api/v1/auto-queue/rebalance', async ({ request }) => {
        const body = (await request.json()) as { item_ids: number[] };
        sizes.push(body.item_ids.length);
        return HttpResponse.json({
          converted: 1,
          created: 2,
          cancelled: 0,
          moved_parts: 6,
          skipped: [{ item_id: body.item_ids[0], reason: 'pinned' }],
        });
      }),
    );

    const result = await api.rebalanceAutoQueueItems(Array.from({ length: 130 }, (_, i) => i + 1));

    expect(sizes).toEqual([64, 64, 2]);
    expect(result.converted).toBe(3);
    expect(result.created).toBe(6);
    expect(result.cancelled).toBe(0);
    expect(result.moved_parts).toBe(18);
    // Every chunk's refusals are kept, in the order they were asked.
    expect(result.skipped).toEqual([
      { item_id: 1, reason: 'pinned' },
      { item_id: 65, reason: 'pinned' },
      { item_id: 129, reason: 'pinned' },
    ]);
  });

  it('sends one request for a list that fits', async () => {
    let calls = 0;
    server.use(
      http.post('/api/v1/auto-queue/rebalance', () => {
        calls += 1;
        return HttpResponse.json({ converted: 1, created: 0, cancelled: 0, moved_parts: 2, skipped: [] });
      }),
    );

    const result = await api.rebalanceAutoQueueItems([1, 2, 3]);

    expect(calls).toBe(1);
    expect(result).toEqual({ converted: 1, created: 0, cancelled: 0, moved_parts: 2, skipped: [] });
  });
});


describe('G01 A auth infrastructure and credential transport', () => {
  it.each(['503', 'offline', 'malformed'] as const)('retains the session when refresh is %s after an expired access token', async failure => {
    const invalidated = vi.fn();
    window.addEventListener('bamdude:auth-invalidated', invalidated);
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => {
      if (String(url).endsWith('/auth/refresh')) {
        if (failure === 'offline') throw new TypeError('Failed to fetch');
        return new Response(JSON.stringify(failure === 'malformed' ? {} : { detail: 'temporarily unavailable' }), { status: failure === '503' ? 503 : 200 });
      }
      return new Response(JSON.stringify({ detail: 'Token has expired' }), { status: 401 });
    });
    try {
      setAuthToken('expired-but-recoverable');
      await expect(api.getCurrentUser()).rejects.toBeDefined();
      expect(getAuthToken()).toBe('expired-but-recoverable');
      expect(localStorageMock.getItem('auth_token')).toBe('expired-but-recoverable');
      expect(invalidated).not.toHaveBeenCalled();
      // The same saved credential recovers on a later request without login.
      fetchSpy.mockImplementation(async (url, init) => String(url).endsWith('/auth/refresh')
        ? new Response(JSON.stringify({ access_token: 'recovered-token' }))
        : new Headers(init?.headers).get('Authorization') === 'Bearer recovered-token'
          ? new Response(JSON.stringify({ id: 5 })) : new Response(JSON.stringify({ detail: 'Token has expired' }), { status: 401 }));
      await expect(api.getCurrentUser()).resolves.toMatchObject({ id: 5 });
      expect(getAuthToken()).toBe('recovered-token');
    } finally {
      fetchSpy.mockRestore();
      window.removeEventListener('bamdude:auth-invalidated', invalidated);
    }
  });

  it('keeps Git draft credentials out of the URL and sends the existing fields only in JSON', async () => {
    let body: unknown;
    let query = '';
    server.use(http.post('/api/v1/git-backup/test', async ({ request }) => {
      query = new URL(request.url).search;
      body = await request.json();
      expect(request.headers.get('Content-Type')).toBe('application/json');
      return HttpResponse.json({ success: true });
    }));
    await api.testGitConnection('https://git.example/team/private', 'canary-secret&unicode-ї', 'gitlab', 'https://git.example/api/v4');
    expect(query).toBe('');
    expect(body).toEqual({ repo_url: 'https://git.example/team/private', token: 'canary-secret&unicode-ї', provider: 'gitlab', api_base_url: 'https://git.example/api/v4' });
  });
});
