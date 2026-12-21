import { useState, useEffect, useId, useRef, useMemo, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import { ExternalLink, Box, Code2, Cog, Loader2, Layers, Check, Maximize2, Minimize2, ChevronDown } from 'lucide-react';
import { Modal } from './Modal';
import { ModelViewer } from './ModelViewer';
import { StepViewMeshPane } from './StepViewMeshPane';
import { GcodePreview } from './GcodePreview';
import { Button } from './Button';
import { MixedFilamentList } from './MixedFilamentList';
import { FullscreenButton } from './FullscreenButton';
import { useElementFullscreen } from '../hooks/useElementFullscreen';
import { api, withMediaToken, type ViewMeshState } from '../api/client';
import { desktopSlicersFor, openInSlicer, type SlicerType, isApiSliceableFileType } from '../utils/slicer';
import { useTheme } from '../contexts/ThemeContext';
import type { ArchivePlatesResponse, LibraryFilePlatesResponse, PlateMetadata } from '../types/plates';

type ViewTab = '3d' | 'gcode';

interface ModelViewerModalProps {
  archiveId?: number;
  libraryFileId?: number;
  title: string;
  fileType?: string;
  /** Plate index recorded on the archive (m038). When set, the modal
   *  pre-selects this plate in multi-plate archives so the 3D viewer
   *  shows the geometry that was actually printed instead of dropping
   *  back to the "All Plates" pseudo-view. */
  archivePlateIndex?: number | null;
  // When set and ``settings.use_slicer_api`` is on, the header's slicer button
  // becomes "Slice" and calls this (in-app SliceModal) instead of launching
  // BambuStudio / Orca externally — so the library preview's slice action
  // matches the file-row Cog. Falls back to the external launcher otherwise.
  onSliceWithBamDude?: () => void;
  /** A STEP file's "Prepare 3D" ended: the file may have a new picture (the page refreshes it). */
  onStepMeshPrepared?: (fileId: number) => void;
  onClose: () => void;
}

interface Capabilities {
  has_model: boolean;
  has_gcode: boolean;
  has_source: boolean;
  build_volume: { x: number; y: number; z: number };
  filament_colors: string[];
  view_mesh?: ViewMeshState;
}

/** A STEP library file opens in the 3D tab through its view mesh, never as the original (spec step-3d-viewer-mesh §8). */
function isStepType(fileType: string | undefined): boolean {
  const normalized = (fileType || '').toLowerCase();
  return normalized === 'step' || normalized === 'stp';
}

interface SlicerSplitButtonProps {
  icon: ReactNode;
  label: string;
  dropdownLabel: string;
  onPrimary: () => void;
  disabled?: boolean;
  items: Array<{ key: string; label: string; onClick: () => void }>;
}

// Split button: the primary half runs the default action, the chevron opens the
// other slicer options.
//
// ⚠️ It exists because the two were mutually exclusive before: with the slicer
// API enabled the modal offered "Slice with BamDude" and nothing else, so
// opening the same file in your own desktop slicer stopped being possible at
// all. Neither is a replacement for the other — the sidecar slices on the
// server, the desktop app is where you go to change something.
//
// ⚠️ Escape is stopped rather than left to bubble: the modal itself closes on
// Escape, and one key press should shut one thing.
function SlicerSplitButton({ icon, label, dropdownLabel, onPrimary, disabled = false, items }: SlicerSplitButtonProps) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  return (
    <div className="relative inline-flex" ref={containerRef}>
      <div className="flex relative z-50">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            setOpen(false);
            onPrimary();
          }}
          disabled={disabled}
          className="rounded-r-none"
        >
          {icon}
          {label}
        </Button>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => setOpen((prev) => !prev)}
          disabled={disabled}
          aria-label={dropdownLabel}
          aria-haspopup="menu"
          aria-expanded={open}
          className="rounded-l-none border-l border-bambu-dark px-2"
        >
          <ChevronDown className={`w-4 h-4 transition-transform ${open ? 'rotate-180' : ''}`} />
        </Button>
      </div>
      {open && (
        <div
          role="menu"
          className="absolute right-0 top-full mt-1 w-56 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-lg z-50 py-1"
        >
          {items.map((item) => (
            <button
              key={item.key}
              type="button"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                item.onClick();
              }}
              className="w-full text-left px-3 py-2 text-sm text-bambu-gray hover:bg-bambu-dark-tertiary hover:text-white transition-colors flex items-center gap-2"
            >
              <ExternalLink className="w-4 h-4 flex-shrink-0" />
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function ModelViewerModal({ archiveId, libraryFileId, title, fileType, archivePlateIndex, onSliceWithBamDude, onStepMeshPrepared, onClose }: ModelViewerModalProps) {
  const { t } = useTranslation();
  const headingId = useId();
  const { resolvedMode: themeMode } = useTheme();
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  // Desktop "Open in Slicer" target — honours the open_in_slicer override,
  // falling back to preferred_slicer (the API-sidecar slicer) when unset (#1329).
  const preferredSlicer: SlicerType = settings?.open_in_slicer || settings?.preferred_slicer || 'bambu_studio';
  const isLibrary = libraryFileId != null;
  const [activeTab, setActiveTab] = useState<ViewTab | null>(null);
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null);
  // the capabilities probe failed: a STEP file then explains that instead of guessing its view mesh
  const [probeFailed, setProbeFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  const isStepFile = isLibrary && isStepType(fileType);
  const [platesData, setPlatesData] = useState<ArchivePlatesResponse | LibraryFilePlatesResponse | null>(null);
  const [platesLoading, setPlatesLoading] = useState(false);
  const [selectedPlateId, setSelectedPlateId] = useState<number | null>(null);
  const [platePage, setPlatePage] = useState(0);
  const [isFullscreen, setIsFullscreen] = useState(false);
  // Real fullscreen (the Fullscreen API), beside "fill the window" above: it
  // takes the VIEWER — tabs and stage — not the panel. The header stays out on
  // purpose: its buttons open dialogs, and a dialog portalled into `body` is
  // not part of what fullscreen shows.
  const viewerRef = useRef<HTMLDivElement>(null);
  const fullscreenToggleRef = useRef<HTMLButtonElement>(null);
  const realFullscreen = useElementFullscreen(viewerRef, fullscreenToggleRef);
  const [platePanelHeight, setPlatePanelHeight] = useState<number | null>(null);
  const [isDraggingDivider, setIsDraggingDivider] = useState(false);
  const [hasCustomSplit, setHasCustomSplit] = useState(false);
  const splitContainerRef = useRef<HTMLDivElement>(null);
  const platesPanelRef = useRef<HTMLDivElement>(null);
  const dividerHeight = 10;
  const minPlateHeight = 160;
  const minViewerPx = 240;
  const minViewerRatio = 0.35;

  useEffect(() => {
    setLoading(true);
    setProbeFailed(false);

    // Library + archive both go through the same probe shape now —
    // backend service ``threemf_capabilities`` powers both endpoints,
    // so we get a real build volume + colours for library files
    // instead of the previous hardcoded 256x256x256 default that
    // mis-rendered the bed for A1 mini / H2D libraries.
    const probe = isLibrary
      ? api.getLibraryFileCapabilities(libraryFileId!)
      : archiveId != null
        ? api.getArchiveCapabilities(archiveId)
        : null;

    if (probe == null) {
      setCapabilities(null);
      setActiveTab(null);
      setLoading(false);
      return;
    }

    // an answer for a file the modal no longer shows never reaches the next one
    let current = true;
    probe
      .then(caps => {
        if (!current) return;
        setCapabilities(caps);
        if (caps.has_model) {
          setActiveTab('3d');
        } else if (caps.has_gcode) {
          setActiveTab('gcode');
        } else {
          setActiveTab(null);
        }
        setLoading(false);
      })
      .catch(() => {
        if (!current) return;
        // Fallback when the probe fails — assume the file has whatever
        // its filename/file_type implies and render with the default
        // bed. Better than blanking the modal entirely on a transient
        // backend error.
        // A STEP file is never "assumed rendered": the 3D tab says the probe failed and shows no original.
        const normalizedType = (fileType || '').toLowerCase();
        const stepFile = isStepType(normalizedType);
        const fallbackHasModel = normalizedType === '3mf' || normalizedType === 'stl' || normalizedType === 'obj' || stepFile;
        const fallbackHasGcode = normalizedType === 'gcode' || normalizedType === '3mf';
        setProbeFailed(true);
        setCapabilities({
          has_model: fallbackHasModel || !fallbackHasGcode,
          has_gcode: fallbackHasGcode,
          has_source: false,
          build_volume: { x: 256, y: 256, z: 256 },
          filament_colors: [],
        });
        setActiveTab(fallbackHasModel ? '3d' : fallbackHasGcode ? 'gcode' : null);
        setLoading(false);
      });
    return () => {
      current = false;
    };
  }, [archiveId, libraryFileId, fileType, isLibrary]);

  useEffect(() => {
    setPlatesLoading(true);
    // For archives we know which plate ran (m038's plate_index) — pre-
    // select it so the 3D viewer shows the actual printed geometry
    // instead of falling back to "All Plates". For library files we
    // start with no selection so the user explicitly picks.
    setSelectedPlateId(isLibrary ? null : (archivePlateIndex ?? null));
    setPlatePage(0);

    if (isLibrary) {
      // Load plates for any 3MF container — both unsliced ``.3mf``
      // (file_type='3mf', has the geometry the 3D viewer renders) and
      // sliced ``.gcode.3mf`` (file_type='gcode' post-m035, has the
      // gcode the G-code viewer renders per-plate). Skip raw .gcode /
      // .stl / etc. — they have no plate concept.
      const normalizedType = (fileType || '').toLowerCase();
      const isContainer = normalizedType === '3mf' || normalizedType === 'gcode';
      if (!libraryFileId || !isContainer) {
        setPlatesData(null);
        setPlatesLoading(false);
        return;
      }
      api.getLibraryFilePlates(libraryFileId)
        .then((data) => setPlatesData(data))
        .catch(() => setPlatesData(null))
        .finally(() => setPlatesLoading(false));
      return;
    }

    if (!archiveId) {
      setPlatesData(null);
      setPlatesLoading(false);
      return;
    }

    api.getArchivePlates(archiveId)
      .then((data) => setPlatesData(data))
      .catch(() => setPlatesData(null))
      .finally(() => setPlatesLoading(false));
  }, [archiveId, fileType, isLibrary, libraryFileId, archivePlateIndex]);

  const plates = useMemo(() => platesData?.plates ?? [], [platesData]);
  const hasMultiplePlates = (platesData?.is_multi_plate ?? false) && plates.length > 1;
  const splitFullscreen = isFullscreen && hasMultiplePlates && activeTab === '3d';
  const selectedPlate: PlateMetadata | null = selectedPlateId == null
    ? null
    : plates.find((plate) => plate.index === selectedPlateId) ?? null;
  const getPlateObjectCount = (plate: PlateMetadata): number => plate.object_count ?? plate.objects?.length ?? 0;
  const totalObjectCount = plates.reduce((sum, plate) => sum + getPlateObjectCount(plate), 0);
  const selectedObjectCount = selectedPlate ? getPlateObjectCount(selectedPlate) : totalObjectCount;
  // Header badge text. Library multi-plate without a picked plate
  // prompts the user to pick one (no "All Plates" pseudo-selection
  // there); archive multi-plate keeps the legacy "All Plates: N
  // objects" because an archive is the artefact of a specific print
  // and rendering all plates is the intentional default.
  const headerBadge: string | null = selectedPlate
    ? `${t('modelViewer.plateNumber', { number: selectedPlate.index })}: ${t('modelViewer.objectCount', { count: selectedObjectCount })}`
    : hasMultiplePlates
      ? isLibrary
        ? t('modelViewer.pickPlate', { defaultValue: 'Pick a plate' })
        : `${t('modelViewer.allPlates')}: ${t('modelViewer.objectCount', { count: totalObjectCount })}`
      : plates.length > 0
        ? t('modelViewer.objectCount', { count: totalObjectCount })
        : null;
  const platesGridRef = useRef<HTMLDivElement>(null);
  const platesViewportRef = useRef<HTMLDivElement>(null);
  const [platesPerPage, setPlatesPerPage] = useState(10);
  const [plateColumns, setPlateColumns] = useState(3);
  const shouldPaginatePlates = plates.length > platesPerPage;
  const totalPlatePages = Math.max(1, Math.ceil(plates.length / platesPerPage));
  const pagedPlates = shouldPaginatePlates
    ? plates.slice(platePage * platesPerPage, (platePage + 1) * platesPerPage)
    : plates;

  useEffect(() => {
    if (!splitFullscreen) {
      setPlatesPerPage(10);
      setPlateColumns(3);
      return;
    }
    const grid = platesGridRef.current;
    const viewport = platesViewportRef.current;
    if (!grid || !viewport) return;
    let rafId = 0;
    const updateLayout = () => {
      const availableWidth = viewport.clientWidth;
      const minButtonWidth = 210;
      const computedCols = Math.floor(availableWidth / minButtonWidth);
      const nextCols = Math.max(3, Math.min(5, computedCols || 3));
      setPlateColumns((prev) => (prev === nextCols ? prev : nextCols));

      const computed = window.getComputedStyle(grid);
      const rowGap = Number.parseFloat(computed.rowGap || '0');
      const firstItem = grid.querySelector<HTMLElement>('button');
      const rowHeight = firstItem?.getBoundingClientRect().height ?? 44;
      const availableHeight = viewport.clientHeight;
      const rows = Math.max(1, Math.floor((availableHeight + rowGap) / (rowHeight + rowGap)));
      const maxSlots = rows * nextCols;
      const nextPerPage = Math.max(1, maxSlots - 1);
      setPlatesPerPage((prev) => (prev === nextPerPage ? prev : nextPerPage));
    };
    const scheduleUpdate = () => {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(updateLayout);
    };
    scheduleUpdate();
    const resizeObserver = new ResizeObserver(scheduleUpdate);
    resizeObserver.observe(viewport);
    resizeObserver.observe(grid);
    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      resizeObserver.disconnect();
    };
  }, [splitFullscreen, plates.length]);

  useEffect(() => {
    if (!shouldPaginatePlates) {
      setPlatePage(0);
      return;
    }
    setPlatePage((prev) => Math.min(prev, totalPlatePages - 1));
  }, [plates.length, shouldPaginatePlates, totalPlatePages]);

  useEffect(() => {
    if (!shouldPaginatePlates || selectedPlateId == null) return;
    const selectedIndex = plates.findIndex((plate) => plate.index === selectedPlateId);
    if (selectedIndex < 0) return;
    const nextPage = Math.floor(selectedIndex / platesPerPage);
    setPlatePage((prev) => (prev === nextPage ? prev : nextPage));
  }, [plates, platesPerPage, selectedPlateId, shouldPaginatePlates]);

  useEffect(() => {
    if (!splitFullscreen) {
      setPlatePanelHeight(null);
      setHasCustomSplit(false);
      return;
    }
    if (hasCustomSplit) return;
    const container = splitContainerRef.current;
    const panel = platesPanelRef.current;
    if (!container || !panel) return;
    const containerHeight = container.clientHeight;
    if (!containerHeight) return;
    const minViewerHeight = Math.max(minViewerPx, containerHeight * minViewerRatio);
    const maxPlateHeight = Math.max(minPlateHeight, containerHeight - dividerHeight - minViewerHeight);
    const desiredHeight = Math.min(panel.scrollHeight, maxPlateHeight);
    setPlatePanelHeight(Math.max(minPlateHeight, desiredHeight));
  }, [splitFullscreen, hasCustomSplit, plates.length, platePage, dividerHeight, minPlateHeight, minViewerPx, minViewerRatio]);

  useEffect(() => {
    if (!isDraggingDivider) return;
    const handleMouseMove = (event: MouseEvent) => {
      const container = splitContainerRef.current;
      if (!container) return;
      const rect = container.getBoundingClientRect();
      const containerHeight = rect.height;
      if (!containerHeight) return;
      const minViewerHeight = Math.max(minViewerPx, containerHeight * minViewerRatio);
      const maxPlateHeight = Math.max(minPlateHeight, containerHeight - dividerHeight - minViewerHeight);
      const nextHeight = Math.min(maxPlateHeight, Math.max(minPlateHeight, event.clientY - rect.top));
      setPlatePanelHeight(nextHeight);
    };
    const handleMouseUp = () => {
      setIsDraggingDivider(false);
      setHasCustomSplit(true);
    };
    document.addEventListener('mousemove', handleMouseMove);
    document.addEventListener('mouseup', handleMouseUp);
    document.body.style.cursor = 'row-resize';
    document.body.style.userSelect = 'none';

    return () => {
      document.removeEventListener('mousemove', handleMouseMove);
      document.removeEventListener('mouseup', handleMouseUp);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
  }, [isDraggingDivider, dividerHeight, minPlateHeight, minViewerPx, minViewerRatio]);

  // Which desktop slicers take this file over a link (upstream e2493132): an
  // archive is always a 3MF; a library file may be an STL only OrcaSlicer takes.
  const handoffSlicers: SlicerType[] = isLibrary
    ? desktopSlicersFor(fileType, preferredSlicer)
    : desktopSlicersFor('3mf', preferredSlicer);
  const canOpenInSlicer = handoffSlicers.length > 0;
  // The preferred slicer when it can take the file; otherwise the one that can,
  // named on the button so nobody wonders why a different application opened.
  const primarySlicer: SlicerType = handoffSlicers[0] ?? preferredSlicer;

  // With the in-app Slicer API enabled, route the header's slicer button into
  // BamDude's own SliceModal (same as the file-row Cog) instead of launching
  // an external slicer. Only for library previews of a sliceable source type,
  // and only when the caller wired an in-app handler.
  // ⚠️ The SIDECAR's list, not the desktop slicers'. A STEP opens fine in the
  // desktop application — which is what the button below still does — but no
  // slicer CLI can load one, so offering the in-app slice only ever produced a
  // failure after the upload. See isApiSliceableFileType.
  const sliceableType = isApiSliceableFileType(fileType);
  const useBamDudeSlicer = Boolean(isLibrary && settings?.use_slicer_api && onSliceWithBamDude && sliceableType);

  // Which slicers the chevron offers. With the sidecar in play the primary
  // action is the server slice, so BOTH desktop slicers belong in the menu;
  // otherwise the primary already is the preferred one, and only the other is
  // worth listing.
  const slicerDropdownTypes: SlicerType[] = useBamDudeSlicer
    ? handoffSlicers
    : handoffSlicers.filter((slicer) => slicer !== primarySlicer);
  const slicerName = (slicer: SlicerType) =>
    slicer === 'orcaslicer' ? t('settings.slicerOrcaSlicer') : t('settings.slicerBambuStudio');
  const primaryHandoffLabel =
    primarySlicer === preferredSlicer
      ? t('modelViewer.openInSlicer')
      : t('modelViewer.openInSlicerWith', { slicer: slicerName(primarySlicer) });
  const slicerDropdownItems = slicerDropdownTypes.map((slicer) => ({
    key: slicer,
    label: t('modelViewer.openInSlicerWith', { slicer: slicerName(slicer) }),
    onClick: () => handleOpenInSlicer(slicer),
  }));

  const handleOpenInSlicer = async (slicer: SlicerType) => {
    if (!canOpenInSlicer) return;
    const filename = title || 'model';
    try {
      if (isLibrary) {
        const { token } = await api.createLibrarySlicerToken(libraryFileId!);
        const path = api.getLibrarySlicerDownloadUrl(libraryFileId!, token, filename, fileType);
        openInSlicer(`${window.location.origin}${path}`, slicer);
      } else {
        const { token } = await api.createArchiveSlicerToken(archiveId!);
        const path = api.getArchiveSlicerDownloadUrl(archiveId!, token, filename);
        openInSlicer(`${window.location.origin}${path}`, slicer);
      }
    } catch {
      // Fallback to direct URL (works when auth is disabled)
      if (isLibrary) {
        const downloadUrl = `${window.location.origin}${api.getLibraryFileDownloadUrl(libraryFileId!)}`;
        openInSlicer(downloadUrl, slicer);
      } else {
        const downloadUrl = `${window.location.origin}${api.getArchiveForSlicer(archiveId!, filename)}`;
        openInSlicer(downloadUrl, slicer);
      }
    }
  };

  return (
    // modal-body: panes
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      size={isFullscreen ? 'full' : '4xl'}
      panelClassName={isFullscreen ? '' : 'h-[80vh]'}
      bodyClassName="flex flex-col"
      header={
        <div className="flex flex-1 items-center justify-between min-w-0">
          <div className="flex items-center gap-3 min-w-0 flex-1 mr-4">
            <h2 id={headingId} className="text-lg font-semibold text-white truncate">{title}</h2>
            {headerBadge && (
              <span className="text-xs text-bambu-gray bg-bambu-dark-tertiary/70 px-2 py-1 rounded whitespace-nowrap">
                {headerBadge}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2">
            {useBamDudeSlicer ? (
              canOpenInSlicer ? (
                <SlicerSplitButton
                  icon={<Cog className="w-4 h-4" />}
                  label={t('slice.action')}
                  dropdownLabel={t('modelViewer.moreSlicerOptions')}
                  onPrimary={() => onSliceWithBamDude?.()}
                  items={slicerDropdownItems}
                />
              ) : (
                // A file the desktop slicers cannot open either — no chevron to
                // offer, so the plain button is the honest control.
                <Button variant="secondary" size="sm" onClick={onSliceWithBamDude}>
                  <Cog className="w-4 h-4" />
                  {t('slice.action')}
                </Button>
              )
            ) : canOpenInSlicer && slicerDropdownItems.length > 0 ? (
              <SlicerSplitButton
                icon={<ExternalLink className="w-4 h-4" />}
                label={primaryHandoffLabel}
                dropdownLabel={t('modelViewer.moreSlicerOptions')}
                onPrimary={() => handleOpenInSlicer(primarySlicer)}
                items={slicerDropdownItems}
              />
            ) : canOpenInSlicer ? (
              // Only one slicer takes this file: no alternative for a chevron.
              <Button variant="secondary" size="sm" onClick={() => handleOpenInSlicer(primarySlicer)}>
                <ExternalLink className="w-4 h-4" />
                {primaryHandoffLabel}
              </Button>
            ) : (
              <Button variant="secondary" size="sm" onClick={() => handleOpenInSlicer(preferredSlicer)} disabled>
                <ExternalLink className="w-4 h-4" />
                {t('modelViewer.openInSlicer')}
              </Button>
            )}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setIsFullscreen((prev) => !prev)}
              aria-label={isFullscreen ? t('modelViewer.restoreSize') : t('modelViewer.fillWindow')} data-hint={isFullscreen ? t('modelViewer.restoreSize') : t('modelViewer.fillWindow')}
            >
              {isFullscreen ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
            </Button>
          </div>
        </div>
      }
    >
      <div
        ref={viewerRef}
        className={`flex min-h-0 flex-1 flex-col ${realFullscreen.active ? 'bg-bambu-dark-secondary' : ''}`}
      >
      {/* Tabs — only render the ones the file actually supports.
          Hides the 3D tab on raw .gcode (no mesh) and the G-code tab
          on unsliced .3mf / .stl / .obj / .step. The whole bar only
          shows when there's at least one tab to render. */}
      {capabilities && (capabilities.has_model || capabilities.has_gcode) && (
        <div className="flex shrink-0 items-center border-b border-bambu-dark-tertiary">
          {capabilities.has_model && (
            <button
              onClick={() => setActiveTab('3d')}
              className={`flex items-center gap-2 px-4 py-3 text-sm font-medium transition-colors ${
                activeTab === '3d'
                  ? 'text-bambu-green border-b-2 border-bambu-green'
                  : 'text-bambu-gray hover:text-white'
              }`}
            >
              <Box className="w-4 h-4" />
              {t('modelViewer.tabs.model')}
            </button>
          )}
          {capabilities.has_gcode && (
            <button
              onClick={() => setActiveTab('gcode')}
              className={`flex items-center gap-2 px-4 py-3 text-sm font-medium transition-colors ${
                activeTab === 'gcode'
                  ? 'text-bambu-green border-b-2 border-bambu-green'
                  : 'text-bambu-gray hover:text-white'
              }`}
            >
              <Code2 className="w-4 h-4" />
              {t('modelViewer.tabs.gcode')}
            </button>
          )}
          {/* Build volume readout — visible context for the bed grid
              rendered under the model / G-code preview. Both viewers
              receive the same value, so the eye can match what's
              drawn against what's reported. Useful for debugging A1
              mini / H2D rendering and as plain "what bed is this
              for" UX sanity. */}
          <div className="ml-auto flex items-center gap-2 pr-2">
          {(activeTab === '3d' || activeTab === 'gcode') && (
            <span
              className="mr-2 text-xs text-bambu-gray font-mono whitespace-nowrap"
              data-hint={t('modelViewer.buildVolumeTooltip', { defaultValue: 'Build volume drawn under the preview' })}
            >
              {t('modelViewer.buildVolumeLabel', { defaultValue: 'Bed' })}{' '}
              {capabilities.build_volume.x}×{capabilities.build_volume.y}×{capabilities.build_volume.z}{' '}
              {t('modelViewer.buildVolumeUnit', { defaultValue: 'mm' })}
            </span>
          )}
          <FullscreenButton
            ref={fullscreenToggleRef}
            fullscreen={realFullscreen}
            className="rounded p-1.5 text-bambu-gray transition-colors hover:bg-bambu-dark hover:text-white"
          />
          </div>
        </div>
      )}

      {/* Keep the viewer inside the modal; each plate list scrolls within its
          height cap so a large export cannot push the canvas out of view. */}
      <div className="min-h-0 flex-1 overflow-hidden p-4">
        {loading ? (
          <div className="w-full h-full flex items-center justify-center">
            <Loader2 className="w-8 h-8 animate-spin text-bambu-green" />
          </div>
        ) : activeTab === '3d' && capabilities ? (
          <div
            ref={splitContainerRef}
            className={`w-full h-full min-h-0 flex flex-col ${splitFullscreen ? 'gap-0' : 'gap-3'}`}
          >
            {hasMultiplePlates && (
              <div
                ref={platesPanelRef}
                style={splitFullscreen && platePanelHeight != null ? { height: platePanelHeight } : undefined}
                className={`min-h-0 flex flex-col shrink-0 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark p-3 ${splitFullscreen ? 'max-h-[60%]' : 'max-h-[40%]'}`}
              >
                <div className="flex shrink-0 items-center gap-2 text-sm text-bambu-gray mb-2">
                  <Layers className="w-4 h-4" />
                  {t('modelViewer.plates')}
                  {platesLoading && <Loader2 className="w-3 h-3 animate-spin" />}
                </div>
                <div className="flex flex-col min-h-0 flex-1">
                    <div
                      ref={platesViewportRef}
                      className="min-h-0 overflow-y-auto overscroll-contain pr-1 flex-1"
                    >
                    <div
                      ref={platesGridRef}
                      className={splitFullscreen ? 'grid gap-2' : 'grid grid-cols-2 md:grid-cols-3 gap-2'}
                      style={splitFullscreen ? { gridTemplateColumns: `repeat(${plateColumns}, minmax(0, 1fr))` } : undefined}
                    >
                      {/* "All Plates" pseudo-selection only meaningful
                          for archives — an archive is the artefact of
                          a print, so seeing every plate at once is
                          valid context. Library files require a
                          specific pick because the viewer needs to
                          know which plate's geometry / gcode to load. */}
                      {!isLibrary && (
                        <button
                          type="button"
                          onClick={() => setSelectedPlateId(null)}
                          className={`flex items-center rounded-lg border text-left transition-colors ${
                            splitFullscreen ? 'gap-1.5 p-1.5 w-full' : 'gap-2 p-2'
                          } ${
                            selectedPlateId == null
                              ? 'border-bambu-green bg-bambu-green/10'
                              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary hover:border-bambu-gray'
                          }`}
                        >
                          <div className={`rounded bg-bambu-dark-tertiary flex items-center justify-center ${
                            splitFullscreen ? 'w-8 h-8' : 'w-10 h-10'
                          }`}>
                            <Layers className={`${splitFullscreen ? 'w-4 h-4' : 'w-5 h-5'} text-bambu-gray`} />
                          </div>
                          <div className="min-w-0 flex-1">
                            <p className={`${splitFullscreen ? 'text-xs' : 'text-sm'} text-white font-medium truncate`}>{t('modelViewer.allPlates')}</p>
                            <p className={`${splitFullscreen ? 'text-[10px]' : 'text-xs'} text-bambu-gray truncate`}>
                              {t('modelViewer.plateCount', { count: plates.length })}
                            </p>
                          </div>
                          {selectedPlateId == null && (
                            <Check className={`${splitFullscreen ? 'w-3.5 h-3.5' : 'w-4 h-4'} text-bambu-green flex-shrink-0`} />
                          )}
                        </button>
                      )}
                      {pagedPlates.map((plate) => (
                        <button
                          key={plate.index}
                          type="button"
                          onClick={() => setSelectedPlateId(plate.index)}
                          className={`flex items-center rounded-lg border text-left transition-colors ${
                            splitFullscreen ? 'gap-1.5 p-1.5 w-full' : 'gap-2 p-2'
                          } ${
                            selectedPlateId === plate.index
                              ? 'border-bambu-green bg-bambu-green/10'
                              : 'border-bambu-dark-tertiary bg-bambu-dark-secondary hover:border-bambu-gray'
                          }`}
                        >
                          {plate.has_thumbnail && plate.thumbnail_url ? (
                            <img
                              src={withMediaToken(plate.thumbnail_url)}
                              alt={t('modelViewer.plateNumber', { number: plate.index })}
                              className={`${splitFullscreen ? 'w-8 h-8' : 'w-10 h-10'} rounded object-cover bg-bambu-dark-tertiary`}
                            />
                          ) : (
                            <div className={`rounded bg-bambu-dark-tertiary flex items-center justify-center ${
                              splitFullscreen ? 'w-8 h-8' : 'w-10 h-10'
                            }`}>
                              <Layers className={`${splitFullscreen ? 'w-4 h-4' : 'w-5 h-5'} text-bambu-gray`} />
                            </div>
                          )}
                          <div className="min-w-0 flex-1">
                            <p className={`${splitFullscreen ? 'text-xs' : 'text-sm'} text-white font-medium truncate`}>
                              {plate.name || t('modelViewer.plateNumber', { number: plate.index })}
                            </p>
                            <p className={`${splitFullscreen ? 'text-[10px]' : 'text-xs'} text-bambu-gray truncate`}>
                              {t('modelViewer.objectCount', { count: plate.object_count ?? plate.objects?.length ?? 0 })}
                            </p>
                          </div>
                          {selectedPlateId === plate.index && (
                            <Check className={`${splitFullscreen ? 'w-3.5 h-3.5' : 'w-4 h-4'} text-bambu-green flex-shrink-0`} />
                          )}
                        </button>
                      ))}
                    </div>
                  </div>
                  {(selectedPlate || shouldPaginatePlates) && (
                    <div className="mt-auto shrink-0 pt-3 flex items-center gap-4 text-xs text-bambu-gray overflow-x-auto">
                      {selectedPlate && (
                        <div className="flex items-center gap-3 whitespace-nowrap">
                          <span>{t('modelViewer.plateNumber', { number: selectedPlate.index })}</span>
                          {selectedPlate.print_time_seconds != null && (
                            <span>{t('modelViewer.eta', { minutes: Math.round(selectedPlate.print_time_seconds / 60) })}</span>
                          )}
                          {selectedPlate.filament_used_grams != null && (
                            <span>{selectedPlate.filament_used_grams.toFixed(1)} g</span>
                          )}
                          {selectedPlate.filaments.length > 0 && (
                            <span>{t('modelViewer.filamentCount', { count: selectedPlate.filaments.length })}</span>
                          )}
                        </div>
                      )}
                      {shouldPaginatePlates && (
                        <div className={`flex items-center gap-2 whitespace-nowrap ${selectedPlate ? 'ml-auto' : ''}`}>
                          <span>{t('modelViewer.pagination.pageOf', { current: platePage + 1, total: totalPlatePages })}</span>
                          <div className="flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => setPlatePage((prev) => Math.max(prev - 1, 0))}
                              disabled={platePage === 0}
                              className={`px-2 py-1 rounded border text-xs ${
                                platePage === 0
                                  ? 'border-bambu-dark-tertiary text-bambu-gray/40 cursor-not-allowed'
                                  : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                              }`}
                            >
                              {t('modelViewer.pagination.prev')}
                            </button>
                            {(() => {
                              const maxVisible = 5;
                              let start = Math.max(0, platePage - Math.floor(maxVisible / 2));
                              const end = Math.min(totalPlatePages, start + maxVisible);
                              if (end - start < maxVisible) {
                                start = Math.max(0, end - maxVisible);
                              }
                              const pages = Array.from({ length: end - start }, (_, i) => start + i);

                              return (
                                <>
                                  {start > 0 && (
                                    <button
                                      type="button"
                                      onClick={() => setPlatePage(0)}
                                      className={`px-2 py-1 rounded border text-xs ${
                                        platePage === 0
                                          ? 'border-bambu-green text-bambu-green'
                                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                                      }`}
                                    >
                                      1
                                    </button>
                                  )}
                                  {start > 1 && <span className="px-1">…</span>}
                                  {pages.map((pageNumber) => (
                                    <button
                                      key={pageNumber}
                                      type="button"
                                      onClick={() => setPlatePage(pageNumber)}
                                      className={`px-2 py-1 rounded border text-xs ${
                                        platePage === pageNumber
                                          ? 'border-bambu-green text-bambu-green'
                                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                                      }`}
                                    >
                                      {pageNumber + 1}
                                    </button>
                                  ))}
                                  {end < totalPlatePages - 1 && <span className="px-1">…</span>}
                                  {end < totalPlatePages && (
                                    <button
                                      type="button"
                                      onClick={() => setPlatePage(totalPlatePages - 1)}
                                      className={`px-2 py-1 rounded border text-xs ${
                                        platePage === totalPlatePages - 1
                                          ? 'border-bambu-green text-bambu-green'
                                          : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                                      }`}
                                    >
                                      {totalPlatePages}
                                    </button>
                                  )}
                                </>
                              );
                            })()}
                            <button
                              type="button"
                              onClick={() => setPlatePage((prev) => Math.min(prev + 1, totalPlatePages - 1))}
                              disabled={platePage >= totalPlatePages - 1}
                              className={`px-2 py-1 rounded border text-xs ${
                                platePage >= totalPlatePages - 1
                                  ? 'border-bambu-dark-tertiary text-bambu-gray/40 cursor-not-allowed'
                                  : 'border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                              }`}
                            >
                              {t('modelViewer.pagination.next')}
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                  {/* The plate's mixes, apart from its filaments (G01·Н §8). */}
                  {selectedPlate && (
                    <MixedFilamentList
                      mixes={selectedPlate.mixed_filaments}
                      filaments={selectedPlate.filaments}
                      className="shrink-0 pt-2"
                    />
                  )}
                </div>
              </div>
            )}
            {splitFullscreen && (
              <div
                role="separator"
                aria-orientation="horizontal"
                onMouseDown={(event) => {
                  event.preventDefault();
                  setIsDraggingDivider(true);
                  setHasCustomSplit(true);
                }}
                className={`h-2 shrink-0 cursor-row-resize flex items-center justify-center ${
                  isDraggingDivider ? 'bg-bambu-dark-tertiary' : 'bg-bambu-dark-secondary/60 hover:bg-bambu-dark-tertiary'
                }`}
              >
                <div className="w-12 h-1 rounded-full bg-bambu-gray/50" />
              </div>
            )}
            <div className="flex-1 min-h-0 overflow-hidden">
              {isStepFile ? (
                <StepViewMeshPane
                  fileId={libraryFileId!}
                  initialState={probeFailed ? 'probe_failed' : (capabilities.view_mesh ?? 'probe_failed')}
                  buildVolume={capabilities.build_volume}
                  theme={themeMode}
                  exportFilename={title}
                  className="w-full h-full"
                  onPrepared={onStepMeshPrepared}
                />
              ) : isLibrary && hasMultiplePlates && selectedPlateId == null ? (
                <div className="w-full h-full flex items-center justify-center text-bambu-gray text-sm">
                  {t('modelViewer.pickPlatePrompt', { defaultValue: 'Pick a plate from the panel above to preview it.' })}
                </div>
              ) : (
                <ModelViewer
                  url={isLibrary
                    ? api.getLibraryFileDownloadUrl(libraryFileId!)
                    : (capabilities.has_source
                      ? api.getSource3mfDownloadUrl(archiveId!)
                      : api.getArchiveDownload(archiveId!))}
                  fileType={fileType}
                  buildVolume={capabilities.build_volume}
                  filamentColors={capabilities.filament_colors}
                  selectedPlateId={selectedPlateId}
                  theme={themeMode}
                  exportFilename={selectedPlate?.name
                    ? `${title}_${selectedPlate.name}`
                    : selectedPlateId != null
                      ? `${title}_plate_${selectedPlateId}`
                      : title}
                  className="w-full h-full"
                />
              )}
            </div>
          </div>
        ) : activeTab === 'gcode' && capabilities ? (
          // Library multi-plate ⇒ same plate-picker layout as the 3D
          // tab, with an empty prompt before a plate is picked, and
          // the gcode URL carrying ?plate_id=N so the lib re-renders
          // when the selection changes. Archive (and library single-
          // plate raw .gcode) keeps the bare viewer — archive's gcode
          // endpoint doesn't accept plate_id and the artefact is by
          // definition a single print.
          isLibrary && hasMultiplePlates ? (
            <div className="w-full h-full min-h-0 flex flex-col gap-3">
              <div
                ref={platesPanelRef}
                className="min-h-0 max-h-[40%] flex shrink-0 flex-col rounded-lg border border-bambu-dark-tertiary bg-bambu-dark p-3"
              >
                <div className="flex shrink-0 items-center gap-2 text-sm text-bambu-gray mb-2">
                  <Layers className="w-4 h-4" />
                  {t('modelViewer.plates')}
                  {platesLoading && <Loader2 className="w-3 h-3 animate-spin" />}
                </div>
                <div className="min-h-0 overflow-y-auto overscroll-contain pr-1 grid grid-cols-2 md:grid-cols-3 gap-2">
                  {plates.map((plate) => (
                    <button
                      key={plate.index}
                      type="button"
                      onClick={() => setSelectedPlateId(plate.index)}
                      className={`flex items-center gap-2 p-2 rounded-lg border text-left transition-colors ${
                        selectedPlateId === plate.index
                          ? 'border-bambu-green bg-bambu-green/10'
                          : 'border-bambu-dark-tertiary bg-bambu-dark-secondary hover:border-bambu-gray'
                      }`}
                    >
                      {plate.has_thumbnail && plate.thumbnail_url ? (
                        <img
                          src={withMediaToken(plate.thumbnail_url)}
                          alt={t('modelViewer.plateNumber', { number: plate.index })}
                          className="w-10 h-10 rounded object-cover bg-bambu-dark-tertiary"
                        />
                      ) : (
                        <div className="w-10 h-10 rounded bg-bambu-dark-tertiary flex items-center justify-center">
                          <Layers className="w-5 h-5 text-bambu-gray" />
                        </div>
                      )}
                      <div className="min-w-0 flex-1">
                        <p className="text-sm text-white font-medium truncate">
                          {plate.name || t('modelViewer.plateNumber', { number: plate.index })}
                        </p>
                        <p className="text-xs text-bambu-gray truncate">
                          {t('modelViewer.objectCount', { count: plate.object_count ?? plate.objects?.length ?? 0 })}
                        </p>
                      </div>
                      {selectedPlateId === plate.index && (
                        <Check className="w-4 h-4 text-bambu-green flex-shrink-0" />
                      )}
                    </button>
                  ))}
                </div>
              </div>
              <div className="flex-1 min-h-0 overflow-hidden">
                {selectedPlateId == null ? (
                  <div className="w-full h-full flex items-center justify-center text-bambu-gray text-sm">
                    {t('modelViewer.pickPlatePrompt', { defaultValue: 'Pick a plate from the panel above to preview it.' })}
                  </div>
                ) : (
                  <GcodePreview
                    gcodeUrl={api.getLibraryFileGcodeUrl(libraryFileId!, selectedPlateId)}
                    buildVolume={capabilities.build_volume}
                    filamentColors={capabilities.filament_colors}
                    theme={themeMode}
                    exportFilename={selectedPlate?.name
                      ? `${title}_${selectedPlate.name}`
                      : `${title}_plate_${selectedPlateId}`}
                    className="w-full h-full"
                  />
                )}
              </div>
            </div>
          ) : (
            <GcodePreview
              gcodeUrl={isLibrary ? api.getLibraryFileGcodeUrl(libraryFileId!) : api.getArchiveGcode(archiveId!)}
              buildVolume={capabilities.build_volume}
              filamentColors={capabilities.filament_colors}
              theme={themeMode}
              exportFilename={title}
              className="w-full h-full"
            />
          )
        ) : (
          <div className="w-full h-full flex items-center justify-center text-bambu-gray">
            {t('modelViewer.noPreview')}
          </div>
        )}
      </div>
      </div>
    </Modal>
  );
}
