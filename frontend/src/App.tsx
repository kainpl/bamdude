import React, { useEffect } from 'react';
import { WorkingPlanNavigationProvider } from './components/projects/WorkingPlanNavigationGuard';
import { createBrowserRouter, RouterProvider, Routes, Route, Navigate, useLocation } from 'react-router';
import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { getInterfaceLanguage } from './i18n/languages';
import { LoadingBlock } from './components/LoadingBlock';
import { api } from './api/client';
import { Layout } from './components/Layout';
import { PrintersPage } from './pages/PrintersPage';
import { ArchivesPage } from './pages/ArchivesPage';
import { QueueNewPage } from './pages/QueueNewPage';
import { FirmwareUpdatePage } from './pages/FirmwareUpdatePage';
import { StatsPage } from './pages/StatsPage';
import { SettingsPage } from './pages/SettingsPage';
import { ProfilesPage } from './pages/ProfilesPage';
import { MaintenancePage } from './pages/MaintenancePage';
import { DowntimePage } from './pages/DowntimePage';
import { DowntimeRecordPage } from './pages/DowntimeRecordPage';
import { SparePartsPage } from './pages/SparePartsPage';
import { SparePartItemPage } from './pages/SparePartItemPage';
import { OrdersPage } from './pages/orders/OrdersPage';
import { ProductsPage } from './pages/products/ProductsPage';
import { ProductPage } from './pages/products/ProductPage';
import { CustomersPage } from './pages/customers/CustomersPage';
import { CustomerPage } from './pages/customers/CustomerPage';
import { StockItemPage } from './pages/stock/StockItemPage';
import { DispatchNotePage } from './pages/stock/DispatchNotePage';
import { WriteOffPage } from './pages/stock/WriteOffPage';
import { StockPage } from './pages/stock/StockPage';
import { OrderPage } from './pages/orders/OrderPage';
import { FileManagerPage } from './pages/FileManagerPage';
import { LibraryTrashPage } from './pages/LibraryTrashPage';
import { ArchiveTrashPage } from './pages/ArchiveTrashPage';
import { ModelSourcesPage } from './pages/ModelSourcesPage';
import { CameraPage } from './pages/CameraPage';
import { StreamOverlayPage } from './pages/StreamOverlayPage';
import { CamWallPage } from './pages/CamWallPage';
import { ExternalLinkPage } from './pages/ExternalLinkPage';
import { GroupEditPage } from './pages/GroupEditPage';
import InventoryPage from './pages/InventoryPage';
import { SystemInfoPage } from './pages/SystemInfoPage';
import { LoginPage } from './pages/LoginPage';
import { SetupPage } from './pages/SetupPage';
import { NotificationCenterPage } from './pages/NotificationCenterPage';
import { ConnectSlicerPage } from './pages/ConnectSlicerPage';
import { useWebSocket } from './hooks/useWebSocket';
import { usePrintProgressTitle } from './hooks/usePrintProgressTitle';
import { useStreamTokenSync } from './hooks/useCameraStreamToken';
import { ThemeProvider } from './contexts/ThemeContext';
import { ToastProvider } from './contexts/ToastContext';
import { HintLayer } from './components/HintLayer';
import { SliceJobTrackerProvider } from './contexts/SliceJobTrackerContext';
import { ManyfoldImportProvider } from './contexts/ManyfoldImportContext';
import { AuthProvider, useAuth } from './contexts/AuthContext';
import { ColorCatalogProvider } from './contexts/ColorCatalogContext';
import { ConnectionProvider } from './contexts/ConnectionContext';
import { useConnectionToast } from './hooks/useConnectionToast';
import { createAppQueryClient } from './utils/appQueryClient';
// Built in `utils/appQueryClient` so a test can build the same client — the
// cache carries the "could not refresh" toast, which is behaviour, not config.
const queryClient = createAppQueryClient();

function WebSocketProvider({ children }: { children: React.ReactNode }) {
  useWebSocket();
  useConnectionToast();
  // Mounted here rather than on the Printers page: the tab title should follow
  // the farm from wherever you are in the app. Inert until the preference is on.
  usePrintProgressTitle();
  return <>{children}</>;
}

function StreamTokenSync() {
  useStreamTokenSync();
  return null;
}

/**
 * Pulls the system language from the server on first mount after auth and
 * makes the interface follow it. Server-side `settings.language` also drives
 * backend outputs (notification templates, maintenance-type names, Telegram
 * bot), and the farm operator sets it once for the whole install, so a
 * browser's auto-detected language never overrides it.
 *
 * A person may choose the interface language of their own browser (the
 * sidebar's globe button, `i18n/languages`): that choice is applied at i18n
 * init and this sync leaves it alone. It never writes the system language.
 */
function LanguageSync({ children }: { children: React.ReactNode }) {
  const { i18n } = useTranslation();
  const syncedRef = React.useRef(false);

  useEffect(() => {
    if (syncedRef.current) return;
    syncedRef.current = true;
    if (getInterfaceLanguage()) return; // this browser's own choice wins
    (async () => {
      try {
        const settings = await api.getUiPreferences();
        const serverLang = settings.language;
        if (serverLang && serverLang !== i18n.language) {
          await i18n.changeLanguage(serverLang);
        }
      } catch {
        // Best-effort — if /settings fails we leave i18n on its detected value.
      }
    })();
  }, [i18n]);

  return <>{children}</>;
}

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const { loading, user, requiresSetup } = useAuth();
  const { t } = useTranslation();
  const location = useLocation();

  if (loading) {
    return <LoadingBlock label={t('common.loading')} className="min-h-screen text-bambu-gray" />;
  }

  // First-boot gate: no admin user yet → the backend's setup middleware 503s
  // everything but /auth/status + /auth/setup. Route the user at /setup so
  // they can create the initial admin instead of bouncing to /login where
  // the form would just fail with "setup required".
  if (requiresSetup) {
    return <Navigate to="/setup" replace />;
  }

  if (!user) {
    // Carry the requested location so LoginPage can send the user back to
    // their deep link after auth (#1750).
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  return <>{children}</>;
}

function PermissionRoute({ permission, children }: { permission: string | string[]; children: React.ReactNode }) {
  // Permission-gated route: any user holding the given permission can enter,
  // not just admins. Individual components below this guard apply their own
  // per-action permission checks (e.g. SettingsPage tabs each consult their
  // own write permission). Used for pages where delegation is supported —
  // settings:read grants read-only Settings, groups:create lets a delegated
  // user open the new-group form, etc.
  const { loading, user, hasPermission, requiresSetup } = useAuth();
  const { t } = useTranslation();
  const location = useLocation();

  if (loading) {
    return <LoadingBlock label={t('common.loading')} className="min-h-screen text-bambu-gray" />;
  }

  if (requiresSetup) {
    return <Navigate to="/setup" replace />;
  }

  if (!user) {
    // Carry the requested location so LoginPage can send the user back to
    // their deep link after auth (#1750).
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  // A list is any of them — a page several domains read (the dispatch note, WS-13 E13 O25).
  const required = (Array.isArray(permission) ? permission : [permission]) as Parameters<typeof hasPermission>[0][];
  if (!required.some((p) => hasPermission(p))) {
    return <Navigate to="/" replace />;
  }

  return <>{children}</>;
}

/** The pages of «Extended maintenance»: by their read, and only while the farm keeps the journal —
 *  switched off they send the caller to the overview (the API answers 404 then). */
function ExtendedMaintenanceRoute({ permission, children }: { permission: string; children: React.ReactNode }) {
  return (
    <PermissionRoute permission={permission}>
      <ExtendedMaintenanceGate>{children}</ExtendedMaintenanceGate>
    </PermissionRoute>
  );
}

function ExtendedMaintenanceGate({ children }: { children: React.ReactNode }) {
  const { t } = useTranslation();
  const { data, isLoading } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: api.getUiPreferences,
    staleTime: 5 * 60 * 1000,
  });
  if (isLoading) return <LoadingBlock label={t('common.loading')} className="min-h-[50vh] text-bambu-gray" />;
  if (data?.extended_maintenance_enabled !== true) return <Navigate to="/maintenance" replace />;
  return <>{children}</>;
}

function SetupRoute({ children }: { children: React.ReactNode }) {
  const { loading, requiresSetup } = useAuth();
  const { t } = useTranslation();

  if (loading) {
    return <LoadingBlock label={t('common.loading')} className="min-h-screen text-bambu-gray" />;
  }

  // Setup is a ONE-TIME bootstrap flow: allow /setup only while the backend
  // still reports ``requires_setup=true``. Once the initial admin exists, a
  // navigation to /setup bounces to /login (returning users can't accidentally
  // re-enter the setup form). Old behaviour keyed off the now-removed
  // ``authEnabled`` opt-in flag (always ``true`` post-0.4.0), which meant
  // fresh installs were immediately redirected away from /setup — breaking
  // first boot.
  if (!requiresSetup) {
    return <Navigate to="/login" replace />;
  }

  return <>{children}</>;
}

// The error boundary is a class component and cannot call useTranslation.
function CrashText({ textKey }: { textKey: string }) {
  const { t } = useTranslation();
  return <>{t(textKey)}</>;
}

class ErrorBoundary extends React.Component<
  { children: React.ReactNode },
  { hasError: boolean; error: Error | null }
> {
  constructor(props: { children: React.ReactNode }) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error) {
    return { hasError: true, error };
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-bambu-dark p-4">
          <div className="max-w-lg w-full bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-xl p-4 text-center">
            <h1 className="text-xl font-bold text-white mb-2"><CrashText textKey="app.crash.title" /></h1>
            <p className="text-bambu-gray text-sm mb-4">{this.state.error?.message}</p>
            <details className="text-left mb-4">
              <summary className="text-xs text-bambu-gray cursor-pointer"><CrashText textKey="app.crash.stackTrace" /></summary>
              <pre className="mt-2 text-xs text-red-700 dark:text-red-400 overflow-auto max-h-48 p-2 bg-bambu-dark rounded">
                {this.state.error?.stack}
              </pre>
            </details>
            <button
              className="px-4 py-2 bg-bambu-green hover:bg-bambu-green-light text-white rounded-lg text-sm"
              onClick={() => {
                this.setState({ hasError: false, error: null });
                window.location.href = '/';
              }}
            >
              <CrashText textKey="app.crash.reload" />
            </button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}

/** Exported for the route tests: the table itself, rendered under a router of their own. */
export function AppRoutes() {
  return (
    <WorkingPlanNavigationProvider>
      <Routes>
        {/* Setup page - only accessible if auth not enabled */}
        <Route path="/setup" element={<SetupRoute><SetupPage /></SetupRoute>} />

        {/* Login page */}
        <Route path="/login" element={<LoginPage />} />

        {/* Camera page - standalone, no layout, no WebSocket (doesn't need real-time updates) */}
        <Route path="/camera/:printerId" element={<CameraPage />} />
        {/* The same page for a camera that belongs to no printer.
            Declared BEFORE nothing in particular — "standalone" is not a
            number, so it cannot collide with the route above. */}
        <Route path="/camera/standalone/:cameraId" element={<CameraPage />} />

        {/* Stream overlay page - standalone for OBS/streaming embeds, no auth required */}
        <Route path="/overlay/:printerId" element={<StreamOverlayPage />} />

        {/* Cam Wall - bookmarkable, and runnable on a login-less kiosk
            screen via ?token= (upstream #2531) */}
        <Route path="/camwall" element={<CamWallPage />} />

        {/* Main app with WebSocket for real-time updates */}
        <Route element={<ProtectedRoute><LanguageSync><WebSocketProvider><Layout /></WebSocketProvider></LanguageSync></ProtectedRoute>}>
          <Route index element={<PrintersPage />} />
          <Route path="archives" element={<ArchivesPage />} />
          <Route path="archives/trash" element={<ArchiveTrashPage />} />
          <Route path="queue" element={<QueueNewPage />} />
          <Route path="firmware" element={<FirmwareUpdatePage />} />
          <Route path="stats" element={<StatsPage />} />
          <Route path="profiles" element={<ProfilesPage />} />
          <Route path="maintenance" element={<MaintenancePage />} />
          <Route path="maintenance/downtime" element={<ExtendedMaintenanceRoute permission="maintenance:read"><DowntimePage /></ExtendedMaintenanceRoute>} />
          <Route path="maintenance/downtime/:recordId" element={<ExtendedMaintenanceRoute permission="maintenance:read"><DowntimeRecordPage /></ExtendedMaintenanceRoute>} />
          <Route path="maintenance/spare-parts" element={<ExtendedMaintenanceRoute permission="spare_parts:read"><SparePartsPage /></ExtendedMaintenanceRoute>} />
          <Route path="maintenance/spare-parts/items/:itemId" element={<ExtendedMaintenanceRoute permission="spare_parts:read"><SparePartItemPage /></ExtendedMaintenanceRoute>} />
          {/* The Workshop by its four reads (WS-13 E13 O13); a dispatch note by any of
              the three domains it belongs to — the server decides the rest (O25). */}
          <Route path="projects" element={<PermissionRoute permission="orders:read"><OrdersPage /></PermissionRoute>} />
          <Route path="projects/:id" element={<PermissionRoute permission="orders:read"><OrderPage /></PermissionRoute>} />
          <Route path="products" element={<PermissionRoute permission="products:read"><ProductsPage /></PermissionRoute>} />
          <Route path="products/:id" element={<PermissionRoute permission="products:read"><ProductPage /></PermissionRoute>} />
          <Route path="customers" element={<PermissionRoute permission="customers:read"><CustomersPage /></PermissionRoute>} />
          <Route path="customers/:id" element={<PermissionRoute permission="customers:read"><CustomerPage /></PermissionRoute>} />
          <Route path="stock" element={<PermissionRoute permission="stock:read"><StockPage /></PermissionRoute>} />
          <Route path="stock/:id" element={<PermissionRoute permission="stock:read"><StockItemPage /></PermissionRoute>} />
          <Route
            path="stock/dispatch-notes/:id"
            element={<PermissionRoute permission={['stock:read', 'orders:read', 'customers:read']}><DispatchNotePage /></PermissionRoute>}
          />
          <Route
            path="stock/write-offs/:id"
            element={<PermissionRoute permission={['stock:read', 'orders:read']}><WriteOffPage /></PermissionRoute>}
          />
          <Route path="inventory" element={<InventoryPage />} />
          <Route path="files" element={<FileManagerPage />} />
          <Route path="files/trash" element={<LibraryTrashPage />} />
          <Route path="model-sources" element={<PermissionRoute permission={['makerworld:view', 'manyfold:view', 'drukarmy:auth']}><ModelSourcesPage /></PermissionRoute>} />
          {/* The page was MakerWorld's alone until Manyfold joined it: old links and bookmarks open that tab. */}
          <Route path="makerworld" element={<Navigate to="/model-sources?tab=makerworld" replace />} />
          <Route path="settings" element={<PermissionRoute permission="settings:read"><SettingsPage /></PermissionRoute>} />
          <Route path="groups/new" element={<PermissionRoute permission="groups:create"><GroupEditPage /></PermissionRoute>} />
          <Route path="groups/:id/edit" element={<PermissionRoute permission="groups:update"><GroupEditPage /></PermissionRoute>} />
          <Route path="users" element={<Navigate to="/settings?tab=users" replace />} />
          <Route path="groups" element={<Navigate to="/settings?tab=users" replace />} />
          <Route path="system" element={<SystemInfoPage />} />
          {/* Every signed-in person: their own code and what they may send to (N37). */}
          <Route path="connect-slicer" element={<ConnectSlicerPage />} />
          <Route path="notifications" element={<PermissionRoute permission="notifications:inbox"><NotificationCenterPage /></PermissionRoute>} />
          <Route path="external/:id" element={<ExternalLinkPage />} />
        </Route>
      </Routes>
    </WorkingPlanNavigationProvider>
  );
}

// A data router owns every navigation, including Back and programmatic links.
const router = createBrowserRouter([{ path: "*", element: <AppRoutes /> }]);

function App() {
  return (
    <ErrorBoundary>
    <ThemeProvider>
      <ToastProvider>
        <QueryClientProvider client={queryClient}>
          <AuthProvider>
            <ConnectionProvider>
            <ColorCatalogProvider>
            <SliceJobTrackerProvider>
            <ManyfoldImportProvider>
            <StreamTokenSync />
            <HintLayer />
            <RouterProvider router={router} />
            </ManyfoldImportProvider>
            </SliceJobTrackerProvider>
            </ColorCatalogProvider>
            </ConnectionProvider>
          </AuthProvider>
        </QueryClientProvider>
      </ToastProvider>
    </ThemeProvider>
    </ErrorBoundary>
  );
}

export default App;
