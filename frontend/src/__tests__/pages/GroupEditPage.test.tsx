/**
 * Tests for the GroupEditPage component.
 *
 * Covers create mode, edit mode, permission search/filtering,
 * select all / clear all, and category-level toggles.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '../utils';
import { GroupEditPage } from '../../pages/GroupEditPage';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';

const mockPermissions = {
  categories: [
    {
      name: 'Printers',
      permissions: [
        { value: 'printers:read', label: 'Read Printers' },
        { value: 'printers:control', label: 'Control Printers' },
        { value: 'printers:clear_plate', label: 'Clear Plate' },
      ],
    },
    {
      name: 'Archives',
      permissions: [
        { value: 'archives:read', label: 'Read Archives' },
        { value: 'archives:create', label: 'Create Archives' },
      ],
    },
  ],
  all_permissions: [
    'printers:read',
    'printers:control',
    'printers:clear_plate',
    'archives:read',
    'archives:create',
  ],
};

const mockGroup = {
  id: 2,
  name: 'Operators',
  description: 'Control printers and manage content',
  permissions: ['printers:read', 'printers:control', 'printers:clear_plate'],
  is_system: true,
  user_count: 3,
  users: [{ id: 1, username: 'admin', is_active: true }],
  created_at: '2024-01-01T00:00:00Z',
  updated_at: '2024-01-01T00:00:00Z',
};

describe('GroupEditPage', () => {
  beforeEach(() => {
    server.use(
      http.get('/api/v1/groups/permissions', () => {
        return HttpResponse.json(mockPermissions);
      }),
      http.get('/api/v1/groups/:id', () => {
        return HttpResponse.json(mockGroup);
      }),
      http.post('/api/v1/groups/', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          id: 10,
          ...body,
          is_system: false,
          user_count: 0,
          created_at: '2024-01-01T00:00:00Z',
          updated_at: '2024-01-01T00:00:00Z',
        });
      }),
      http.patch('/api/v1/groups/:id', async ({ request }) => {
        const body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          ...mockGroup,
          ...body,
        });
      })
    );
  });

  describe('create mode', () => {
    it('renders create title when no id param', async () => {
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Create Group')).toBeInTheDocument();
      });
    });

    it('shows permission categories', async () => {
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Printers')).toBeInTheDocument();
      });
      expect(screen.getByText('Archives')).toBeInTheDocument();
    });

    it('shows individual permissions', async () => {
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Read Printers')).toBeInTheDocument();
      });
      expect(screen.getByText('Control Printers')).toBeInTheDocument();
      expect(screen.getByText('Clear Plate')).toBeInTheDocument();
      expect(screen.getByText('Read Archives')).toBeInTheDocument();
      expect(screen.getByText('Create Archives')).toBeInTheDocument();
    });

    it('shows 0 selected initially', async () => {
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText(/0 selected/)).toBeInTheDocument();
      });
    });

    it('shows save and cancel buttons', async () => {
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Save')).toBeInTheDocument();
      });
      expect(screen.getByText('Cancel')).toBeInTheDocument();
    });
  });

  describe('permission interactions', () => {
    it('toggles individual permission on click', async () => {
      const user = userEvent.setup();
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Read Printers')).toBeInTheDocument();
      });

      const checkbox = screen.getByText('Read Printers').closest('label')!.querySelector('input')!;
      await user.click(checkbox);

      await waitFor(() => {
        expect(screen.getByText(/1 selected/)).toBeInTheDocument();
      });
    });

    it('select all selects all permissions', async () => {
      const user = userEvent.setup();
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Select All')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Select All'));

      await waitFor(() => {
        expect(screen.getByText(/5 selected/)).toBeInTheDocument();
      });
    });

    it('clear all deselects all permissions', async () => {
      const user = userEvent.setup();
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Select All')).toBeInTheDocument();
      });

      await user.click(screen.getByText('Select All'));
      await waitFor(() => {
        expect(screen.getByText(/5 selected/)).toBeInTheDocument();
      });

      await user.click(screen.getByText('Clear All'));
      await waitFor(() => {
        expect(screen.getByText(/0 selected/)).toBeInTheDocument();
      });
    });

    it('filters permissions by search', async () => {
      const user = userEvent.setup();
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Read Printers')).toBeInTheDocument();
      });

      const searchInput = screen.getByPlaceholderText('Search permissions...');
      await user.type(searchInput, 'Clear');

      await waitFor(() => {
        expect(screen.getByText('Clear Plate')).toBeInTheDocument();
        expect(screen.queryByText('Read Printers')).not.toBeInTheDocument();
        expect(screen.queryByText('Archives')).not.toBeInTheDocument();
      });
    });

    it('shows no results message for empty search', async () => {
      const user = userEvent.setup();
      render(<GroupEditPage />);

      await waitFor(() => {
        expect(screen.getByText('Read Printers')).toBeInTheDocument();
      });

      const searchInput = screen.getByPlaceholderText('Search permissions...');
      await user.type(searchInput, 'zzzznonexistent');

      await waitFor(() => {
        expect(screen.getByText('No permissions match your search')).toBeInTheDocument();
      });
    });
  });

  describe('admin-only rights', () => {
    it('marks the rights only an administrator can use', async () => {
      server.use(
        http.get('/api/v1/groups/permissions', () =>
          HttpResponse.json({
            categories: [
              {
                name: 'Users',
                permissions: [
                  { value: 'users:read', label: 'Read Users' },
                  { value: 'users:create', label: 'Create Users' },
                  { value: 'users:update', label: 'Update Users' },
                ],
              },
            ],
            all_permissions: ['users:read', 'users:create', 'users:update'],
          }),
        ),
      );
      render(<GroupEditPage />);

      const create = await screen.findByText('Create Users');
      const hint = /Takes effect only for administrators/;
      expect(create.parentElement).toHaveTextContent(hint);
      expect(screen.getByText('Read Users').parentElement).not.toHaveTextContent(hint);
      expect(screen.getByText('Update Users').parentElement).not.toHaveTextContent(hint);
      expect(screen.getAllByText(hint)).toHaveLength(1);
    });
  });

  describe('filament access (N52)', () => {
    // `/groups/:id` also matches `/groups/permissions`: an override keeps that one first.
    const permissionsFirst = http.get('/api/v1/groups/permissions', () => HttpResponse.json(mockPermissions));

    /** The editor at a group's own address, so `useParams` names it. */
    const renderAt = async (path: string) => {
      const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
      const { MemoryRouter, Routes, Route } = await import('react-router');
      const { AuthProvider } = await import('../../contexts/AuthContext');
      const { ToastProvider } = await import('../../contexts/ToastContext');
      const { ThemeProvider } = await import('../../contexts/ThemeContext');
      const { render: rtlRender } = await import('@testing-library/react');
      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      rtlRender(
        <QueryClientProvider client={queryClient}>
          <ThemeProvider>
            <ToastProvider>
              <AuthProvider>
                <MemoryRouter initialEntries={[path]}>
                  <Routes>
                    <Route path="/groups/new" element={<GroupEditPage />} />
                    <Route path="/groups/:id/edit" element={<GroupEditPage />} />
                    <Route path="/settings" element={<div>Settings</div>} />
                  </Routes>
                </MemoryRouter>
              </AuthProvider>
            </ToastProvider>
          </ThemeProvider>
        </QueryClientProvider>,
      );
    };

    it('stores the rules as the server will, a value typed and not added included', async () => {
      let body: Record<string, unknown> | undefined;
      server.use(
        http.post('/api/v1/groups/', async ({ request }) => {
          body = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ id: 10, ...body, is_system: false, user_count: 0 });
        }),
      );
      const user = userEvent.setup();
      render(<GroupEditPage />);

      expect(await screen.findByText('Not limited: members may print with any filament.')).toBeInTheDocument();
      await user.click(screen.getByRole('checkbox', { name: 'Limit filaments' }));
      await user.click(screen.getByRole('radio', { name: 'Allow only these filaments' }));
      // An empty allow list allows nothing, and the card says so.
      expect(screen.getByRole('status')).toHaveTextContent('With no rules, an allow list blocks every filament.');

      await user.type(screen.getByLabelText('Rule value'), ' petg {Enter}');
      expect(screen.queryByRole('status')).not.toBeInTheDocument();
      await user.selectOptions(screen.getByRole('combobox', { name: 'Rule kind' }), 'filament_id');
      await user.type(screen.getByLabelText('Rule value'), 'GFL99');
      await user.type(screen.getByPlaceholderText('Enter group name'), 'PETG only');
      await user.click(screen.getByText('Save'));

      await waitFor(() => expect(body).toBeDefined());
      expect(body).toMatchObject({
        restrict_filaments: true,
        filament_rule_mode: 'allow',
        filament_rules: [
          { match: 'material', value: 'PETG' },
          { match: 'filament_id', value: 'GFL99' },
        ],
      });
    });

    it('switching the limit off drops what was typed and not added', async () => {
      let body: Record<string, unknown> | undefined;
      server.use(
        http.post('/api/v1/groups/', async ({ request }) => {
          body = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ id: 10, ...body, is_system: false, user_count: 0 });
        }),
      );
      const user = userEvent.setup();
      render(<GroupEditPage />);

      const limit = await screen.findByRole('checkbox', { name: 'Limit filaments' });
      await user.click(limit);
      await user.type(screen.getByLabelText('Rule value'), 'ABS');
      await user.click(limit);
      await user.type(screen.getByPlaceholderText('Enter group name'), 'Everyone');
      await user.click(screen.getByText('Save'));

      await waitFor(() => expect(body).toBeDefined());
      expect(body).toMatchObject({ restrict_filaments: false, filament_rules: [] });
    });

    it('Administrators is never limited: a note instead of the controls, and no access sent', async () => {
      let body: Record<string, unknown> | undefined;
      server.use(
        permissionsFirst,
        http.get('/api/v1/groups/:id', () =>
          HttpResponse.json({ ...mockGroup, id: 1, name: 'Administrators', restrict_filaments: false }),
        ),
        http.patch('/api/v1/groups/:id', async ({ request }) => {
          body = (await request.json()) as Record<string, unknown>;
          return HttpResponse.json({ ...mockGroup, id: 1, name: 'Administrators' });
        }),
      );
      const user = userEvent.setup();
      await renderAt('/groups/1/edit');

      expect(await screen.findByText('Administrators can always print with every filament.')).toBeInTheDocument();
      expect(screen.queryByRole('checkbox', { name: 'Limit filaments' })).not.toBeInTheDocument();
      await user.click(screen.getByText('Save'));

      await waitFor(() => expect(body).toBeDefined());
      expect(body).not.toHaveProperty('restrict_filaments');
      expect(body).not.toHaveProperty('filament_rule_mode');
      expect(body).not.toHaveProperty('filament_rules');
    });

    it('shows a group\'s stored rules', async () => {
      server.use(
        permissionsFirst,
        http.get('/api/v1/groups/:id', () =>
          HttpResponse.json({
            ...mockGroup,
            restrict_filaments: true,
            filament_rule_mode: 'block',
            filament_rules: [{ match: 'material', value: 'ABS' }, { match: 'filament_id', value: 'GFB99' }],
          }),
        ),
      );
      await renderAt('/groups/2/edit');

      expect(await screen.findByRole('button', { name: 'Remove ABS' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Remove GFB99' })).toBeInTheDocument();
      expect(screen.getByRole('radio', { name: 'Block these filaments' })).toBeChecked();
    });
  });

  describe('cache invalidation after save (#1083)', () => {
    it('primes the single-group detail cache with the update response body', async () => {
      // Regression for #1083: before the fix, onSuccess only invalidated the
      // ['groups'] list query. The ['group', id] detail cache stayed stale
      // under the global 60s staleTime, so reopening the editor showed the
      // pre-update snapshot. The fix invalidates the detail key AND primes
      // the cache with the server response so a re-mount sees fresh data.
      const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
      const { MemoryRouter, Routes, Route } = await import('react-router');
      const { AuthProvider } = await import('../../contexts/AuthContext');
      const { ToastProvider } = await import('../../contexts/ToastContext');
      const { ThemeProvider } = await import('../../contexts/ThemeContext');
      const { render: rtlRender } = await import('@testing-library/react');

      const queryClient = new QueryClient({
        defaultOptions: { queries: { staleTime: 60_000, retry: false } },
      });
      const user = userEvent.setup();

      const wrapper = (
        <QueryClientProvider client={queryClient}>
          <ThemeProvider>
            <ToastProvider>
              <AuthProvider>
                <MemoryRouter initialEntries={['/groups/2/edit']}>
                  <Routes>
                    <Route path="/groups/:id/edit" element={<GroupEditPage />} />
                    <Route path="/settings" element={<div>Settings</div>} />
                  </Routes>
                </MemoryRouter>
              </AuthProvider>
            </ToastProvider>
          </ThemeProvider>
        </QueryClientProvider>
      );
      rtlRender(wrapper);

      // Wait for the group to load
      await waitFor(() => {
        expect(screen.getByDisplayValue('Operators')).toBeInTheDocument();
      });

      // Change permissions then save
      await waitFor(() => {
        expect(screen.getByText('Read Archives')).toBeInTheDocument();
      });
      const archivesCheckbox = screen.getByText('Read Archives').closest('label')!.querySelector('input')!;
      await user.click(archivesCheckbox);

      await user.click(screen.getByText('Save'));

      // Wait for navigation (redirect to /settings)
      await waitFor(() => {
        expect(screen.getByText('Settings')).toBeInTheDocument();
      });

      // After save, the detail cache must have been primed with the server
      // response (mocked PATCH returns {...mockGroup, ...body}). The next
      // mount should read the cached body, not the stale pre-update payload.
      const cached = queryClient.getQueryData(['group', '2']) as { permissions: string[] } | undefined;
      expect(cached).toBeDefined();
      expect(cached!.permissions).toContain('archives:read');
    });
  });
});
