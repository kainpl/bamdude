/**
 * Test utilities and wrapper components.
 */

import React from 'react';
import { render, waitFor } from '@testing-library/react';
import type { RenderOptions, waitForOptions } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter } from 'react-router';
import { ThemeProvider } from '../contexts/ThemeContext';
import { ToastProvider } from '../contexts/ToastContext';
import { AuthProvider } from '../contexts/AuthContext';
import { EmbeddedCameraProvider } from '../contexts/EmbeddedCameraContext';
import { HintLayer } from '../components/HintLayer';
import { setAuthToken } from '../api/client';

// BamDude has always-on auth (see CLAUDE.md). AuthContext will not load a user
// unless a token is already present when checkAuthStatus runs — otherwise every
// hasPermission call falls through to `permissionSet.has(...)` on an empty set
// and everything that uses `hasPermission(...)` as a gate (most nav items,
// many UI actions) disappears from the DOM. Seed a synthetic token via the
// canonical setter so api/client's module-level cache stays consistent with
// localStorage. Test files that vi.mock '../api/client' need to include
// setAuthToken in their mock factory — see utils.tsx guard below.
if (typeof setAuthToken === 'function') {
  setAuthToken('test-admin-token');
} else if (typeof localStorage !== 'undefined') {
  localStorage.setItem('auth_token', 'test-admin-token');
}

// Create a new QueryClient for each test
function createTestQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
      },
      mutations: {
        retry: false,
      },
    },
  });
}

interface AllProvidersProps {
  children: React.ReactNode;
}

function AllProviders({ children }: AllProvidersProps) {
  const queryClient = createTestQueryClient();

  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        {/* Tests that exercise server theme synchronization mount their own provider. */}
        <ThemeProvider syncServer={false}>
          <AuthProvider>
            {/* In the app the floating camera window is the shell's (Layout).
                A page rendered on its own gets the same owner here, so its
                camera buttons open the window they open in the app. */}
            <ToastProvider><EmbeddedCameraProvider>{children}</EmbeddedCameraProvider></ToastProvider>
            <HintLayer />
          </AuthProvider>
        </ThemeProvider>
      </BrowserRouter>
    </QueryClientProvider>
  );
}

/**
 * Custom render function that wraps components with all providers.
 */
function customRender(
  ui: React.ReactElement,
  options?: Omit<RenderOptions, 'wrapper'>
) {
  return render(ui, { wrapper: AllProviders, ...options });
}

// Re-export everything from testing-library
export * from '@testing-library/react';

// Override render with our custom render
export { customRender as render };

/**
 * Elements by their hover hint (`data-hint`, the app's themed `title`): the
 * stand-in for `*ByTitle` queries. A string matches the whole hint, a RegExp
 * any part of it; `within` narrows to a container.
 */
export function queryAllByHint(match: string | RegExp, within: ParentNode = document.body): HTMLElement[] {
  return Array.from(within.querySelectorAll<HTMLElement>('[data-hint]')).filter((element) => {
    const hint = element.dataset.hint ?? '';
    return typeof match === 'string' ? hint === match : match.test(hint);
  });
}

export function queryByHint(match: string | RegExp, within?: ParentNode): HTMLElement | null {
  const found = queryAllByHint(match, within);
  if (found.length > 1) throw new Error(`Found ${found.length} elements with the hint ${String(match)}`);
  return found[0] ?? null;
}

export function getAllByHint(match: string | RegExp, within?: ParentNode): HTMLElement[] {
  const found = queryAllByHint(match, within);
  if (!found.length) throw new Error(`No element with the hint ${String(match)}`);
  return found;
}

export function getByHint(match: string | RegExp, within?: ParentNode): HTMLElement {
  const found = getAllByHint(match, within);
  if (found.length > 1) throw new Error(`Found ${found.length} elements with the hint ${String(match)}`);
  return found[0];
}

export function findByHint(match: string | RegExp, within?: ParentNode, options?: waitForOptions): Promise<HTMLElement> {
  return waitFor(() => getByHint(match, within), options);
}

export function findAllByHint(match: string | RegExp, within?: ParentNode, options?: waitForOptions): Promise<HTMLElement[]> {
  return waitFor(() => getAllByHint(match, within), options);
}
