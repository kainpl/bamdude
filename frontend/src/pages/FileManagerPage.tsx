import {
  useState,
  useRef,
  useCallback,
  useId,
  useMemo,
  useEffect,
  type DragEvent,
  // Aliased: the DOM's own MouseEvent is still the right type for the
  // native listener below, and importing React's under the same name would
  // silently retype it.
  type MouseEvent as ReactMouseEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { useNavigate, useSearchParams } from 'react-router';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import {
  FolderOpen,
  Loader2,
  Plus,
  Upload,
  Trash2,
  Download,
  MoreVertical,
  ChevronLeft,
  ChevronRight,
  FolderPlus,
  FileBox,
  FileText,
  Info,
  Clock,
  HardDrive,
  Package,
  File,
  MoveRight,
  Check,
  CheckSquare,
  Square,
  LayoutGrid,
  List,
  Columns3,
  Search,
  SlidersHorizontal,
  ArrowUpNarrowWide,
  ArrowDownWideNarrow,
  AlertTriangle,
  X,
  Link2,
  Briefcase,
  Printer,
  Pencil,
  Play,
  Image,
  User,
  Box,
  History,
  RefreshCw,
  Lock,
  FolderSymlink,
  WrapText,
  ListCollapse,
  Layers,
  Cog,
  ExternalLink,
  Tag as TagIcon,
  ClipboardList,
  FolderKanban,
  ShieldCheck,
  Users,
} from 'lucide-react';
import { api, ApiError } from '../api/client';
import type {
  LibraryFolderTree,
  LibraryFileListItem,
  LibraryFileListParams,
  LibraryFolderCreate,
  ExternalFolderCreate,
  AppSettings,
  Permission,
} from '../api/client';
import { useLibraryScanProgress, type LibraryScanState } from '../hooks/useLibraryScanProgress';
import { useStepThumbnailJobs, type StepJobSummary } from '../hooks/useStepThumbnailJobs';
import { isCadThumbnailType, offersThumbnail } from '../utils/meshPreviewTypes';
import { countByReason, stepRefusalCode, thumbnailReasonKey } from '../utils/stepThumbnailReasons';
import { Button } from '../components/Button';
import { CardActionMenu, CardActionMenuItem } from '../components/CardActionMenu';
import { SwapDeclarationModal } from '../components/SwapDeclarationModal';
import { ListViewToggle } from '../components/ListViewToggle';
import { usePersistedState, parseLibraryView, type LibraryView } from '../hooks/usePersistedState';
import { Select } from '../components/Select';
import { Modal } from '../components/Modal';
import { PaginationBar } from '../components/PaginationBar';
import { ConfirmModal } from '../components/ConfirmModal';
import { QueueSpoolDeleteNote } from '../components/QueueSpoolDeleteNote';
import { LibraryPlateGalleryModal } from '../components/LibraryPlateGallery';
import { PrintModal } from '../components/PrintModal';
import { SliceModal } from '../components/SliceModal';
import { ModelViewerModal } from '../components/ModelViewerModal';
import { ModelCardModal } from '../components/ModelCardModal';
import { FileUploadModal } from '../components/FileUploadModal';
import { FolderReadmePanel } from '../components/FolderReadmePanel';
import { FolderTreePicker } from '../components/FolderTreePicker';
import { LibraryFileNotesButton } from '../components/LibraryFileNotesButton';
import { PurgeOldFilesModal } from '../components/PurgeOldFilesModal';
import { TrashSplitButton } from '../components/TrashSplitButton';
import { MakerWorldIcon } from '../components/BrandIcons';
import { useToast } from '../contexts/ToastContext';
import { useAnchoredPosition } from '../hooks/useAnchoredPosition';
import { useAuth } from '../contexts/AuthContext';
import { isHttpLink } from '../utils/httpLink';
import { formatDateTime, formatDuration, type TimeFormat, type DateFormat } from '../utils/date';
import { fileActivityAt, formatFileSize } from '../utils/file';
import { FileTagBadges } from '../components/FileTagBadges';
import { PlateObjectsPreviewModal } from '../components/PlateObjectsPreviewModal';
import { SkipObjectsIcon } from '../components/SkipObjectsModal';
import { getTagStyle, is3mf, isPrintable, isSliceable, isMultiPlate } from '../lib/fileTags';
import { figuresAt, formatMaterials, plateAt, plateSlices, plateThumbnailUrl, step } from '../lib/plateBrowsing';
import { PlanFromFilesModal } from '../components/library/PlanFromFilesModal';
import { AssembleProjectModal, type AssembleMode } from '../components/library/AssembleProjectModal';
import { desktopSlicerAccepts, isApiSliceableFileType, openInSlicer, type SlicerType } from '../utils/slicer';
import { LibraryTagsModal } from '../components/LibraryTagsModal';
import { LibraryUserTagPills } from '../components/LibraryUserTagPills';
import { ImagePreviewModal } from '../components/ImagePreviewModal';
import { PdfPreviewModal } from '../components/PdfPreviewModal';
import { LibraryFileDetailsModal } from '../components/LibraryFileDetailsModal';
import { NewVersionDialog } from '../components/library/NewVersionDialog';
import { VersionMigrationModal } from '../components/library/VersionMigrationModal';
import { LibraryFileMarks } from '../components/LibraryFileMarks';
import { hasModelViewer, isPdf, isViewableImage, previewKindOf } from '../utils/filePreview';
import { BulkTagsPickerModal } from '../components/BulkTagsPickerModal';
import { FileTagsPopover, type TagsPopoverAnchor } from '../components/FileTagsPopover';
import { QueueSequencer } from '../components/QueueSequencer';
import { libraryTagsQueryKey } from '../utils/libraryTagsQuery';
import { LinkToProductsModal } from '../components/products/LinkToProductsModal';
import { AddToOrderDialog } from '../components/projects/add-to-order/AddToOrderDialog';
import { plateFileOf } from '../components/projects/add-to-order/addToOrderState';
import { invalidateProductCatalog, invalidateProductFiles, invalidateQueueViews } from '../utils/queryInvalidation';
import { canLinkFile, canLinkFolder, moveChangesProducts } from '../utils/workshopRights';
import { canWriteInto, writableFolders } from '../utils/folderTree';
import { MoveFolderModal } from '../components/library/MoveFolderModal';
import { LibraryColumnsView, type ColumnFilters } from '../components/library/LibraryColumnsView';
import { canMoveFolder, canMoveFolders, folderMoveRefusalText, isMovableFolder } from '../utils/folderMove';
import { isOsFileDrag, useLibraryDragDrop, type LibraryDragDrop } from '../hooks/useLibraryDragDrop';
import { QueuedImg } from '../components/QueuedImg';

type SortField = 'name' | 'date' | 'size' | 'type';
type SortDirection = 'asc' | 'desc';
type TFunction = (key: string, options?: Record<string, unknown>) => string;

/**
 * Debounces a rapidly-changing value (300ms, same as ArchivesPage's search
 * box) — both the search box and the username filter below are free-text
 * fields that would otherwise fire one server round-trip per keystroke.
 */
function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

// Common `LibraryFile.file_type` values — a STABLE baseline for the filter
// dropdown, NOT a closed set. `detect_file_type` (backend/app/services/
// library_helpers.py:74-80) ends in `return ext[1:]`: any extension becomes
// its own file_type (plus `"unknown"` for none), so a MakerWorld ZIP's
// `instructions.pdf` / `notes.txt`, or any future extension, produces a type
// this list has never heard of. `_SCANNABLE_EXTENSIONS`
// (backend/app/api/routes/library.py) only gates EXTERNAL FOLDER
// SCANNING — plain uploads and ZIP imports are not restricted to it. The
// `fileTypes` memo below unions this list with whatever `file_type` values
// are actually present in the CURRENT page's response (task 2 fix round,
// 2026-08-29), so an oddball type on this page is still offered even though
// it isn't common enough to hardcode here.
const COMMON_LIBRARY_FILE_TYPES = [
  '3mf', 'gcode', 'stl', 'obj', 'step', 'stp',
  'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'md',
] as const;

// New Folder Modal
interface NewFolderModalProps {
  parentId: number | null;
  /** Where the folder will land, for the destination line. */
  parentName: string | null;
  /** True when the current selection is an external folder — the new folder
   *  then goes to the ROOT (virtual folders cannot live inside a mirrored
   *  filesystem), and the modal says so instead of landing there silently. */
  externalRedirected: boolean;
  onClose: () => void;
  onSave: (data: LibraryFolderCreate) => void;
  isLoading: boolean;
  t: TFunction;
}

function NewFolderModal({ parentId, parentName, externalRedirected, onClose, onSave, isLoading, t }: NewFolderModalProps) {
  const [name, setName] = useState('');
  const headingId = useId();

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSave({ name: name.trim(), parent_id: parentId });
  };

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      header={
        <div className="min-w-0">
          <h2 id={headingId} className="text-lg font-semibold text-white">{t('fileManager.newFolder')}</h2>
          <p className="text-xs text-bambu-gray mt-1">
            {t('fileManager.newFolderDestination', {
              destination: parentId !== null && parentName ? parentName : t('fileManager.allFiles'),
            })}
          </p>
          {externalRedirected && (
            <p className="text-xs text-amber-600 dark:text-amber-400 mt-1">
              {t('fileManager.newFolderExternalRedirect')}
            </p>
          )}
        </div>
      }
      size="sm"
    >
      <form onSubmit={handleSubmit} className="p-4 space-y-4">
        <div>
          <label className="block text-sm font-medium text-white mb-1">
            {t('fileManager.folderName')}
          </label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="w-full bg-bambu-dark border border-bambu-dark-tertiary rounded px-3 py-2 text-white placeholder-bambu-gray focus:outline-none focus:border-bambu-green"
            placeholder={t('fileManager.folderNamePlaceholder')}
            autoFocus
            required
          />
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={!name.trim() || isLoading}>
            {isLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : t('common.create')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// External Folder Modal
interface ExternalFolderModalProps {
  onClose: () => void;
  onSave: (data: ExternalFolderCreate) => void;
  isLoading: boolean;
  t: TFunction;
}

function ExternalFolderModal({ onClose, onSave, isLoading, t }: ExternalFolderModalProps) {
  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const [readonly, setReadonly] = useState(true);
  const [showHidden, setShowHidden] = useState(false);
  const headingId = useId();

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSave({
      name: name.trim(),
      external_path: path.trim(),
      readonly,
      show_hidden: showHidden,
    });
  };

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      header={
        <div className="min-w-0">
          <h2 id={headingId} className="text-lg font-semibold text-white flex items-center gap-2">
            <FolderSymlink className="w-5 h-5 text-bambu-green" />
            {t('fileManager.linkExternalFolder')}
          </h2>
          <p className="text-sm text-bambu-gray mt-1">{t('fileManager.linkExternalFolderDescription')}</p>
        </div>
      }
      size="md"
    >
      <form onSubmit={handleSubmit} className="p-4 space-y-4">
        <div>
          <label className="block text-sm font-medium text-white mb-1">
            {t('fileManager.folderName')}
          </label>
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className="w-full bg-bambu-dark border border-bambu-dark-tertiary rounded px-3 py-2 text-white placeholder-bambu-gray focus:outline-none focus:border-bambu-green"
            placeholder={t('fileManager.externalFolderNamePlaceholder')}
            autoFocus
            required
          />
        </div>
        <div>
          <label className="block text-sm font-medium text-white mb-1">
            {t('fileManager.externalPath')}
          </label>
          <input
            type="text"
            value={path}
            onChange={(e) => setPath(e.target.value)}
            className="accent-bambu-green w-full bg-bambu-dark border border-bambu-dark-tertiary rounded px-3 py-2 text-white placeholder-bambu-gray focus:outline-none focus:border-bambu-green font-mono text-sm"
            placeholder="/mnt/nas/3d-prints"
            required
          />
          <p className="text-xs text-bambu-gray mt-1">{t('fileManager.externalPathHelp')}</p>
        </div>
        <div className="space-y-2">
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={readonly}
              onChange={(e) => setReadonly(e.target.checked)}
              className="accent-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
            />
            <span className="text-sm text-white">{t('fileManager.readOnly')}</span>
            <span className="text-xs text-bambu-gray">({t('fileManager.readOnlyHelp')})</span>
          </label>
          <label className="flex items-center gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={showHidden}
              onChange={(e) => setShowHidden(e.target.checked)}
              className="accent-bambu-green rounded border-bambu-dark-tertiary bg-bambu-dark text-bambu-green focus:ring-bambu-green"
            />
            <span className="text-sm text-white">{t('fileManager.showHiddenFiles')}</span>
          </label>
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={!name.trim() || !path.trim() || isLoading}>
            {isLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : t('fileManager.linkFolder')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// Rename Modal
interface RenameModalProps {
  type: 'file' | 'folder';
  currentName: string;
  onClose: () => void;
  onSave: (newName: string) => void;
  isLoading: boolean;
  t: TFunction;
}

// FAT32/exFAT-illegal characters — mirrors backend validate_print_filename so
// the user gets instant feedback (Bambu Studio parity) instead of a round-trip
// 400 or an obscure FTP 553 at print time (#1540).
const INVALID_FILENAME_CHARS = '<>:"/\\|?*';

function RenameModal({ type, currentName, onClose, onSave, isLoading, t }: RenameModalProps) {
  // For files, separate the extension so users can only edit the base name
  // Handle compound extensions like .gcode.3mf
  const fileExtension = type === 'file' ? (currentName.match(/(\.gcode\.3mf|\.3mf|\.gcode)$/i)?.[1] ?? '') : '';
  const baseName = type === 'file' && fileExtension ? currentName.slice(0, -fileExtension.length) : currentName;
  const [name, setName] = useState(baseName);

  // First offending character (null when clean). Trailing space/dot are also
  // illegal on the SD card but the extension is re-appended for files, so we
  // only surface the character-set violation inline here.
  const invalidChar = [...name].find((ch) => INVALID_FILENAME_CHARS.includes(ch) || ch.charCodeAt(0) < 0x20) ?? null;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (invalidChar) return;
    const fullName = type === 'file' ? name.trim() + fileExtension : name.trim();
    if (name.trim() && fullName !== currentName) {
      onSave(fullName);
    }
  };

  return (
    <Modal
      onClose={onClose}
      title={type === 'file' ? t('fileManager.renameFile') : t('fileManager.renameFolder')}
      size="sm"
    >
      <form onSubmit={handleSubmit} className="p-4 space-y-4">
        <div>
          <label className="block text-sm font-medium text-white mb-1">
            {t('common.name')}
          </label>
          <div className="flex items-center bg-bambu-dark border border-bambu-dark-tertiary rounded focus-within:border-bambu-green">
            <input
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              className="flex-1 bg-transparent px-3 py-2 text-white placeholder-bambu-gray focus:outline-none min-w-0"
              autoFocus
              required
            />
            {fileExtension && (
              <span className="pr-3 text-bambu-gray text-sm select-none whitespace-nowrap">{fileExtension}</span>
            )}
          </div>
          {invalidChar && (
            <p className="mt-1 text-sm text-red-700 dark:text-red-400">
              {t('fileManager.invalidFilenameChar', { char: invalidChar })}
            </p>
          )}
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button type="submit" disabled={!name.trim() || name.trim() === baseName || isLoading || !!invalidChar}>
            {isLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : t('common.rename')}
          </Button>
        </div>
      </form>
    </Modal>
  );
}

// Move Files Modal
interface MoveFilesModalProps {
  folders: LibraryFolderTree[];
  /** The files being moved — their products decide which folders a move may reach. */
  files: LibraryFileListItem[];
  currentFolderId: number | null;
  /** `products:update`: a move that changes a file's products needs it (WS-13 E13 B01). */
  canChangeProducts: boolean;
  onClose: () => void;
  onMove: (folderId: number | null) => void;
  isLoading: boolean;
  t: TFunction;
}

function MoveFilesModal({ folders, files, currentFolderId, canChangeProducts, onClose, onMove, isLoading, t }: MoveFilesModalProps) {
  const [targetFolder, setTargetFolder] = useState<number | null>(null);
  // A move replaces each file's products with the folder's (the root has none), so a
  // folder that would change them is not offered without the right to change orders —
  // the server refuses it anyway, and the dialog says why rather than failing after.
  const productsOf = (folderId: number | null) =>
    folderId == null
      ? []
      : (writableFolders(folders).find((row) => row.folder.id === folderId)?.folder.products ?? []).map((p) => p.id);
  const locked = (folderId: number | null) =>
    !canChangeProducts && moveChangesProducts(files, productsOf(folderId));
  const anyLocked = [null, ...writableFolders(folders).map((row) => row.folder.id)].some(
    (id) => id !== currentFolderId && locked(id),
  );

  return (
    <Modal
      onClose={onClose}
      title={t('fileManager.moveFiles', { count: files.length })}
      size="sm"
    >
      <div className="p-4 space-y-4">
        <FolderTreePicker
          folders={folders}
          value={targetFolder}
          onChange={setTargetFolder}
          rootLabel={t('fileManager.rootNoFolder')}
          disabledId={currentFolderId}
          disabledLabel={t('fileManager.current')}
          locked={locked}
          lockedLabel={t('fileManager.moveChangesProducts')}
        />
        {anyLocked && <p className="text-xs text-bambu-gray">{t('fileManager.moveChangesProductsHint')}</p>}
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            {t('common.cancel')}
          </Button>
          <Button onClick={() => onMove(targetFolder)} disabled={isLoading || locked(targetFolder)}>
            {isLoading ? <Loader2 className="w-4 h-4 animate-spin" /> : t('common.move')}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

/**
 * A file's or folder's product links: a button that manages them where the caller may
 * link (WS-13 E13 B06), the same mark read-only where not — the links stay visible.
 */
function LinkedMark({ onManage, className, manageClassName, title, children }: {
  onManage?: (e: ReactMouseEvent) => void;
  className: string;
  /** The hover look, only on the button. */
  manageClassName: string;
  title: string;
  children: ReactNode;
}) {
  return onManage ? (
    <button onClick={onManage} className={`${className} ${manageClassName}`} aria-label={title} data-hint={title}>
      {children}
    </button>
  ) : (
    <span className={className} data-hint={title}>
      {children}
    </span>
  );
}

// Folder Tree Item
interface FolderTreeItemProps {
  folder: LibraryFolderTree;
  selectedFolderId: number | null;
  onSelect: (id: number | null) => void;
  onDelete: (id: number) => void;
  onLink: (folder: LibraryFolderTree) => void;
  onRename: (folder: LibraryFolderTree) => void;
  onMove: (folder: LibraryFolderTree) => void;
  /** Make the folder shared with everyone, or private again (N56) — offered when the server's `can_share` says so. */
  onToggleShared: (folder: LibraryFolderTree) => void;
  /** Branches opened or closed by hand (or by a selection), by folder id — kept by the
   *  page so a folder that moves elsewhere in the tree keeps its branch as it was. */
  expandedOverrides: Record<number, boolean>;
  onExpandedChange: (folderId: number, expanded: boolean) => void;
  /** Drag a folder, or drop a folder or files onto one. */
  dnd: LibraryDragDrop;
  depth?: number;
  wrapNames?: boolean;
  defaultExpanded?: boolean;
  hasPermission: (permission: Permission) => boolean;
  t: TFunction;
  timeFormat: TimeFormat;
  dateFormat: DateFormat;
}

/** The controls of a file's card or row — a double click on one of them is its own. */
const OWN_CONTROL = 'button, a, input, select, textarea, label, [role="menu"], [role="menuitem"], [role="dialog"]';

/**
 * "Open" for a file's card or row: a double click, or Enter while the item
 * ITSELF has the focus — spread onto its root element.
 *
 * ⚠️ React events bubble through the React tree, so a double click inside a
 * dialog or a menu this item rendered (the notes thread, the ⋮ menu — both
 * portalled into `body`) arrives here too: only a target the root really
 * contains counts, and none of its own controls.
 * A file nothing opens gets no handlers and no tab stop.
 */
function openHandlers(file: LibraryFileListItem, onOpen: ((file: LibraryFileListItem) => void) | undefined) {
  if (!onOpen || previewKindOf(file) === null) return {};
  return {
    tabIndex: 0,
    onDoubleClick: (e: ReactMouseEvent<HTMLElement>) => {
      const target = e.target as Element;
      if (!e.currentTarget.contains(target)) return;
      const control = target.closest(OWN_CONTROL);
      if (control && control !== e.currentTarget) return;
      // The second click of the pair selected the word under it.
      window.getSelection?.()?.removeAllRanges();
      onOpen(file);
    },
    onKeyDown: (e: ReactKeyboardEvent<HTMLElement>) => {
      if (e.key !== 'Enter' || e.target !== e.currentTarget) return;
      e.preventDefault();
      onOpen(file);
    },
  };
}

/** How a folder looks while a drag is over it: a legal target, or one that is not allowed. */
const DROP_STATE_CLASS = {
  legal: 'ring-2 ring-inset ring-bambu-green bg-bambu-green/10',
  illegal: 'opacity-50 cursor-not-allowed',
  none: '',
} as const;

function containsFolder(folder: LibraryFolderTree, folderId: number): boolean {
  return folder.id === folderId || folder.children.some((child) => containsFolder(child, folderId));
}

function FolderTreeItem({ folder, selectedFolderId, onSelect, onDelete, onLink, onRename, onMove, onToggleShared, expandedOverrides, onExpandedChange, dnd, depth = 0, wrapNames = false, defaultExpanded = true, hasPermission, t, timeFormat, dateFormat }: FolderTreeItemProps) {
  const hasChildren = folder.children.length > 0;
  // Start compact, but never hide a folder selected through a deep-link (or
  // after returning from another page): every ancestor is expanded until
  // the selected row is visible.
  const containsSelectedFolder = selectedFolderId !== null && containsFolder(folder, selectedFolderId);
  const expanded = expandedOverrides[folder.id] ?? (defaultExpanded || containsSelectedFolder);
  const setExpanded = (next: boolean) => onExpandedChange(folder.id, next);
  const [showActions, setShowActions] = useState(false);
  const folderId = folder.id;

  useEffect(() => {
    if (hasChildren && containsSelectedFolder) {
      onExpandedChange(folderId, true);
    }
  }, [containsSelectedFolder, hasChildren, folderId, onExpandedChange]);
  // m158: folders link to PRODUCTS. A product that has left the catalog keeps
  // its chip — the link is a fact about the folder, not an offer to make one.
  const linkedTo = folder.products;
  const isLinked = linkedTo.length > 0;
  const isExternal = folder.is_external;
  const canLink = canLinkFolder(hasPermission);
  // The row has no room for a date column — the order icon → name → lock →
  // link → count → menu is deliberate and keeps every row's right edge aligned.
  // So the sort key lives in the name's tooltip, where it explains why a folder
  // sits where it does under "sort by activity" (#2680). Omitted entirely when
  // the server sent nothing rather than shown as an empty line.
  const nameTitle = folder.latest_activity_at
    ? `${folder.name}\n${t('fileManager.lastActivity')}: ${formatDateTime(folder.latest_activity_at, timeFormat, dateFormat)}`
    : folder.name;

  return (
    <div>
      <div
        data-folder-row={folder.id}
        {...dnd.folderDragProps(folder)}
        {...dnd.dropProps(folder.id, hasChildren && !expanded)}
        className={`group flex items-center gap-1 px-2 py-1.5 rounded cursor-pointer transition-colors ${
          selectedFolderId === folder.id
            ? 'bg-bambu-green/20 text-bambu-green'
            : 'hover:bg-bambu-dark text-white'
        } ${DROP_STATE_CLASS[dnd.dropState(folder.id) ?? 'none']}`}
        style={{ paddingLeft: `${8 + depth * 12}px` }}
        onClick={() => onSelect(folder.id)}
      >
        {hasChildren ? (
          <button
            onClick={(e) => {
              e.stopPropagation();
              setExpanded(!expanded);
            }}
            className="p-0.5 hover:bg-bambu-dark-tertiary rounded"
          >
            <ChevronRight className={`w-3.5 h-3.5 transition-transform ${expanded ? 'rotate-90' : ''}`} />
          </button>
        ) : (
          <div className="w-4.5" />
        )}
        {isExternal ? (
          <FolderSymlink className="w-4 h-4 text-purple-600 dark:text-purple-400 flex-shrink-0" />
        ) : (
          <FolderOpen className="w-4 h-4 text-bambu-green flex-shrink-0" />
        )}
        <span className={`text-sm flex-1 min-w-0 ${wrapNames ? 'break-all' : 'truncate'}`} data-hint={nameTitle}>{folder.name}</span>
        {/* Read-only indicator for external folders — non-interactive
            metadata, kept adjacent to the name. */}
        {isExternal && folder.external_readonly && (
          <span data-hint={t('fileManager.readOnly')}>
            <Lock className="w-3 h-3 text-amber-600 dark:text-amber-400 flex-shrink-0" />
          </span>
        )}
        {/* Shared with everyone (N56). A mount is always shared, so it says nothing there. */}
        {folder.shared && !isExternal && (
          <span data-hint={t('fileManager.sharedFolder')} data-testid="folder-shared-mark">
            <Users className="w-3 h-3 text-bambu-gray flex-shrink-0" />
          </span>
        )}
        {/* Order across all rows is strictly: link/unlink → count → menu,
            so the count sits right next to the three-dots trigger and the
            row's right edge stays vertically aligned regardless of whether
            the folder is linked, external, or empty. */}
        {isLinked ? (
          <LinkedMark
            onManage={canLink ? (e) => { e.stopPropagation(); onLink(folder); } : undefined}
            className="flex-shrink-0 flex items-center gap-1 text-xs px-1.5 py-0.5 rounded bg-blue-100 dark:bg-blue-500/20 text-blue-700 dark:text-blue-400"
            manageClassName="hover:bg-blue-200 dark:hover:bg-blue-500/30 transition-colors"
            title={linkedTo.map(p => p.name).join(', ')}
          >
            <Link2 className="w-3 h-3" />
            <Briefcase className="w-3 h-3" />
            {linkedTo.length > 1 && (
              <span className="text-[10px] font-semibold">×{linkedTo.length}</span>
            )}
          </LinkedMark>
        ) : !isExternal && canLink ? (
          <button
            onClick={(e) => { e.stopPropagation(); onLink(folder); }}
            className="flex-shrink-0 p-1 rounded hover:bg-bambu-dark-tertiary"
            aria-label={t('fileManager.linkToProducts')} data-hint={t('fileManager.linkToProducts')}
          >
            <Link2 className="w-3.5 h-3.5 text-bambu-gray hover:text-bambu-green" />
          </button>
        ) : null}
        {folder.file_count > 0 && (
          <span className="flex-shrink-0 text-xs text-bambu-gray">{folder.file_count}</span>
        )}
        <div className={`flex-shrink-0 flex items-center gap-0.5 transition-opacity ${wrapNames ? '' : 'can-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100'}`} onClick={(e) => e.stopPropagation()}>
          <div className="relative">
            <button
              onClick={() => setShowActions(!showActions)}
              className="p-1 rounded hover:bg-bambu-dark-tertiary"
            >
              <MoreVertical className="w-3.5 h-3.5 text-bambu-gray" />
            </button>
            {showActions && (
              <>
                {/* not-a-modal: menu */}
                <div className="fixed inset-0 z-10" onClick={() => setShowActions(false)} />
                <div className="absolute right-0 top-full mt-1 z-20 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 min-w-[120px]">
                {/* The server says what this user may do with the folder (N56):
                    `library:update_all` anything, the owner their own. */}
                {(() => {
                  const canRename = folder.can_rename ?? hasPermission('library:update_all');
                  const why = canRename
                    ? undefined
                    : hasPermission('library:update_own')
                      ? t('fileManager.onlyOwnerRenamesFolder')
                      : t('fileManager.noPermissionRenameFolder');
                  return (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canRename ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canRename) { onRename(folder); setShowActions(false); } }}
                  disabled={!canRename}
                  data-hint={why}
                >
                  <Pencil className="w-3.5 h-3.5" />
                  {t('common.rename')}
                </button>
                  );
                })()}
                {/* Moving asks what renaming asks. An external folder is a
                    directory of its share and stays where the share has it;
                    the entry says so rather than vanishing. */}
                {(() => {
                  const why = !canMoveFolders(hasPermission)
                    ? t('fileManager.moveFolder.noPermission')
                    : !isMovableFolder(folder)
                      ? t('fileManager.moveFolder.externalFixed')
                      : !canMoveFolder(folder, hasPermission)
                        ? t('fileManager.moveFolder.onlyOwner')
                        : undefined;
                  return (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    why ? 'text-bambu-gray cursor-not-allowed' : 'text-white hover:bg-bambu-dark'
                  }`}
                  onClick={() => { if (!why) { onMove(folder); setShowActions(false); } }}
                  disabled={!!why}
                  data-hint={why}
                >
                  <MoveRight className="w-3.5 h-3.5" />
                  {t('fileManager.moveFolder.action')}
                </button>
                  );
                })()}
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canLink ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canLink) { onLink(folder); setShowActions(false); } }}
                  disabled={!canLink}
                  data-hint={
                    !hasPermission('library:update_all')
                      ? t('fileManager.noPermissionLinkFolder')
                      : !canLink
                        ? t('fileManager.noPermissionLinkProducts')
                        : undefined
                  }
                >
                  <Link2 className="w-3.5 h-3.5" />
                  {isLinked ? t('fileManager.changeLink') : t('fileManager.linkTo')}
                </button>
                {/* Shared with everyone, or private again (N56, owner decision D3): the
                    owner or `library:update_all`; a mount is always shared. */}
                {folder.can_share && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onToggleShared(folder); setShowActions(false); }}
                  data-hint={t('fileManager.shareFolderHint')}
                >
                  <Users className="w-3.5 h-3.5" />
                  {folder.shared ? t('fileManager.unshareFolder') : t('fileManager.shareFolder')}
                </button>
                )}
                {/* The server says who may delete the folder (N56): `library:delete_all`
                    anything; the owner when everything in it — trashed files too,
                    which this tree cannot see — is theirs; an ownerless folder only
                    empty (#1781). A response without the flag keeps the old hint. */}
                {(() => {
                  const looksEmpty = folder.file_count === 0 && folder.children.length === 0;
                  const canDelete =
                    folder.can_delete ??
                    (hasPermission('library:delete_all') ||
                      (hasPermission('library:delete_own') && looksEmpty && !folder.is_external));
                  const why = !canDelete
                    ? hasPermission('library:delete_own')
                      ? t('fileManager.onlyOwnFolders')
                      : t('fileManager.noPermissionDeleteFolder')
                    : undefined;
                  return (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canDelete ? 'text-red-700 dark:text-red-400 hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canDelete) { onDelete(folder.id); setShowActions(false); } }}
                  disabled={!canDelete}
                  data-hint={why}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  {t('common.delete')}
                </button>
                  );
                })()}
              </div>
              </>
            )}
          </div>
        </div>
      </div>
      {hasChildren && expanded && (
        <div>
          {folder.children.map((child) => (
            <FolderTreeItem
              key={child.id}
              folder={child}
              selectedFolderId={selectedFolderId}
              onSelect={onSelect}
              onDelete={onDelete}
              onLink={onLink}
              onRename={onRename}
              onMove={onMove}
              onToggleShared={onToggleShared}
              expandedOverrides={expandedOverrides}
              onExpandedChange={onExpandedChange}
              dnd={dnd}
              depth={depth + 1}
              wrapNames={wrapNames}
              defaultExpanded={defaultExpanded}
              hasPermission={hasPermission}
              t={t}
              timeFormat={timeFormat}
              dateFormat={dateFormat}
            />
          ))}
        </div>
      )}
    </div>
  );
}

// Slice-related predicates moved to ``lib/fileTags`` so FileCard /
// FileListActions and the bulk-action handlers all read
// from the same ``file_tags`` source. ``isPrintable(file)`` /
// ``isSliceable(file)`` / ``isMultiPlate(file)`` replace the two
// filename-suffix helpers that used to live here.

function canAssembleFile(file: LibraryFileListItem): boolean {
  return ['stl', 'obj', 'step', 'stp'].includes((file.file_type ?? '').toLowerCase());
}

// File Card
interface FileCardProps {
  file: LibraryFileListItem;
  isSelected: boolean;
  onSelect: (id: number) => void;
  /** Open the archive (print history) filtered to this file's prints. */
  onOpenArchives: (file: LibraryFileListItem) => void;
  onDelete: (id: number) => void;
  onDownload: (id: number) => void;
  onAddToQueue?: (id: number) => void;
  onPrint?: (file: LibraryFileListItem) => void;
  onSlice?: (file: LibraryFileListItem) => void;
  onOpenInSlicer?: (file: LibraryFileListItem) => void;
  useSlicerApi?: boolean;
  desktopSlicer?: SlicerType;
  onPreview3d?: (file: LibraryFileListItem) => void;
  /** "Open": a double click on the card, or Enter while it has the focus. */
  onOpen?: (file: LibraryFileListItem) => void;
  /** Open an image file in the viewer — offered for the picture types only. */
  onViewImage?: (file: LibraryFileListItem) => void;
  /** Open a PDF in the viewer. */
  onViewPdf?: (file: LibraryFileListItem) => void;
  /** Open the file's details: its facts and the operator's own link. */
  onDetails?: (file: LibraryFileListItem) => void;
  /** «Upload a new version» of a sliced file (spec library-file-new-version r3, §1). */
  onNewVersion?: (file: LibraryFileListItem) => void;
  /** Open the wizard that moves the jobs still on the file's previous version (§5). */
  onVersionLag?: (file: LibraryFileListItem) => void;
  onRename?: (file: LibraryFileListItem) => void;
  onSwapDeclaration?: (file: LibraryFileListItem) => void;
  onAssemble?: (file: LibraryFileListItem) => void;
  onRelayout?: (file: LibraryFileListItem) => void;
  onLink?: (file: LibraryFileListItem) => void;
  onGenerateThumbnail?: (file: LibraryFileListItem) => void;
  /** Cancel this file's STEP thumbnail job — offered in the menu while one runs. */
  onCancelThumbnail?: (file: LibraryFileListItem) => void;
  /** A background STEP thumbnail job is running for this file (its old picture stays meanwhile). */
  thumbnailJobActive?: boolean;
  onPlateGallery?: (file: LibraryFileListItem, plateIndex?: number) => void;
  /** «Add to order…» on this file (WS-13 E13 C01). */
  onAddToOrder?: (file: LibraryFileListItem) => void;
  /** Open the model card — what the 3MF says about itself. ⚠️ `.3mf` only:
   *  there is no card to read in an STL, and an entry that always answers
   *  "nothing here" is worse than no entry. */
  onModelCard?: (file: LibraryFileListItem) => void;
  /** Move this one file — the toolbar's Move, without the checkbox dance. */
  onMove?: (file: LibraryFileListItem) => void;
  /** Makes the card draggable onto a folder (absent where it may not be moved). */
  dragProps?: ReturnType<LibraryDragDrop['fileDragProps']>;
  /** Per-file tag popover; the anchor is where the entry was clicked. */
  onTags?: (file: LibraryFileListItem, anchor: TagsPopoverAnchor) => void;
  /** #1268 — click a user-tag chip to toggle it in the filter rail. */
  onTagClick?: (tagId: number) => void;
  thumbnailVersion?: number;
  /** True while a thumbnail-regeneration mutation is in flight for THIS
   *  file. Drives the loading overlay on the card thumbnail so the
   *  operator sees the action took effect (otherwise it ran fully in
   *  the background with no visual feedback). */
  isRegeneratingThumbnail?: boolean;
  hasPermission: (permission: Permission) => boolean;
  canModify: (resource: 'queue' | 'archives' | 'library', action: 'update' | 'delete' | 'reprint', createdById: number | null | undefined) => boolean;
  authEnabled: boolean;
  timeFormat?: TimeFormat;
  dateFormat?: DateFormat;
  t: TFunction;
}

/**
 * The box of the card or row that owns `trigger`, for anchoring the tag
 * popover.
 *
 * Measured from the ⋮ TRIGGER rather than from the clicked menu entry: the menu
 * is portal-rendered at the document root, so a menu item has no DOM ancestry
 * back to its file. Falls back to the trigger's own box if the marker is
 * missing, which puts the panel beside the button instead of nowhere.
 */
function anchorFrom(
  trigger: HTMLElement | null,
  selector: string,
  placement: 'card' | 'row',
): TagsPopoverAnchor {
  const el = trigger?.closest(selector) ?? trigger;
  const r = el?.getBoundingClientRect();
  return {
    rect: r
      ? { top: r.top, right: r.right, bottom: r.bottom, height: r.height }
      : { top: 0, right: 0, bottom: 0, height: 0 },
    placement,
  };
}

/**
 * Whether a file row offers its Slice / Open-in-slicer entry at all.
 *
 * With the sidecar, only what a slicer CLI loads (no STEP). Without it, only
 * what the configured desktop slicer takes over its LINK — Bambu Studio refuses
 * anything but a 3MF there, before fetching (upstream e2493132); an entry that
 * could only fail is worse than none.
 */
function offersSliceEntry(
  file: LibraryFileListItem,
  useSlicerApi: boolean | undefined,
  desktopSlicer: SlicerType | undefined,
): boolean {
  if (!isSliceable(file)) return false;
  if (useSlicerApi) return isApiSliceableFileType(file.file_type);
  return desktopSlicerAccepts(file.file_type, desktopSlicer ?? 'bambu_studio');
}

/**
 * The thumbnail entry of both per-file menus. STL/OBJ and PDF follow the file's own update right; a STEP picture is made in
 * the background and its button is library:update_all's alone (spec §5). While a STEP job runs the entry cancels it.
 */
function ThumbnailMenuEntry({ file, t, hasPermission, canModify, onGenerate, onCancel, jobActive, close }: {
  file: LibraryFileListItem;
  t: TFunction;
  hasPermission: (permission: Permission) => boolean;
  canModify: (resource: 'queue' | 'archives' | 'library', action: 'update' | 'delete' | 'reprint', createdById: number | null | undefined) => boolean;
  onGenerate: (f: LibraryFileListItem) => void;
  onCancel?: (f: LibraryFileListItem) => void;
  jobActive?: boolean;
  close: () => void;
}) {
  if (!offersThumbnail(file.file_type)) return null;
  const cad = isCadThumbnailType(file.file_type);
  if (cad && jobActive && onCancel && hasPermission('library:update_all')) {
    return (
      <button
        className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
        onClick={() => { onCancel(file); close(); }}
      >
        <X className="w-3.5 h-3.5" />
        {t('fileManager.stepThumbnail.cancel')}
      </button>
    );
  }
  const allowed = cad ? hasPermission('library:update_all') : canModify('library', 'update', file.created_by_id);
  const refusal = cad ? t('fileManager.stepThumbnail.noPermission') : t('fileManager.noPermissionGenerateThumbnail');
  return (
    <button
      className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${allowed ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
      onClick={() => { if (allowed) { onGenerate(file); close(); } }}
      disabled={!allowed}
      data-hint={!allowed ? refusal : undefined}
    >
      <Image className="w-3.5 h-3.5" />
      {t('fileManager.generateThumbnail')}
    </button>
  );
}

/** The files that take a version: the ones a printer prints (spec library-file-new-version r3, §1). */
function takesVersion(file: LibraryFileListItem): boolean {
  return file.file_type === '3mf' || file.file_type === 'gcode';
}

function FileListActions({ file, t, hasPermission, canModify, onPrint, onSchedule, onAddToOrder, onSlice, onAssemble, onRelayout, onOpenInSlicer, useSlicerApi, desktopSlicer, onPreview3d, onViewImage, onViewPdf, onDetails, onNewVersion, onModelCard, onDownload, onRename, onSwapDeclaration, onGenerateThumbnail, onCancelThumbnail, thumbnailJobActive, onMove, onTags, onDelete }: {
  file: LibraryFileListItem;
  t: TFunction;
  hasPermission: (permission: Permission) => boolean;
  canModify: (resource: 'queue' | 'archives' | 'library', action: 'update' | 'delete' | 'reprint', createdById: number | null | undefined) => boolean;
  onPrint: (f: LibraryFileListItem) => void;
  onSchedule: (f: LibraryFileListItem) => void;
  onAddToOrder?: (f: LibraryFileListItem) => void;
  onSlice?: (f: LibraryFileListItem) => void;
  onOpenInSlicer?: (f: LibraryFileListItem) => void;
  useSlicerApi?: boolean;
  desktopSlicer?: SlicerType;
  onPreview3d: (f: LibraryFileListItem) => void;
  onViewImage?: (f: LibraryFileListItem) => void;
  onViewPdf?: (f: LibraryFileListItem) => void;
  onDetails?: (f: LibraryFileListItem) => void;
  onNewVersion?: (f: LibraryFileListItem) => void;
  onModelCard?: (f: LibraryFileListItem) => void;
  onDownload: (id: number) => void;
  onRename: (f: LibraryFileListItem) => void;
  /** The file's swap declaration for future prints (swap-source-declaration spec r3 §7). */
  onSwapDeclaration?: (f: LibraryFileListItem) => void;
  onAssemble?: (f: LibraryFileListItem) => void;
  onRelayout?: (f: LibraryFileListItem) => void;
  onGenerateThumbnail: (f: LibraryFileListItem) => void;
  onCancelThumbnail?: (f: LibraryFileListItem) => void;
  thumbnailJobActive?: boolean;
  onMove?: (f: LibraryFileListItem) => void;
  onTags?: (f: LibraryFileListItem, anchor: TagsPopoverAnchor) => void;
  onDelete: (id: number) => void;
}) {
  // ⚠️ The two modes need different permissions: slicing through the sidecar
  // writes a new library file, while opening in a desktop slicer is a download.
  const sliceDisabled = useSlicerApi ? !hasPermission('library:upload') : !hasPermission('library:read');
  const [open, setOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  // Every close hands the focus back to the trigger — the WAI-ARIA menu-button
  // contract, and what lets a dialog opened from an item return focus somewhere
  // real: useDialogFocus remembers `document.activeElement` when the dialog
  // opens, and by then this menu (and the item just clicked) is gone.
  const closeMenu = () => {
    setOpen(false);
    triggerRef.current?.focus();
  };
  // Portal-rendered dropdown escapes the list container's `overflow-hidden`,
  // so the menu isn't clipped inside the row. The coordinates come from the
  // trigger's own box and are recomputed on scroll/resize — the same
  // arithmetic, in the same hook, as the grid cards' `CardActionMenu`, which
  // portals for a different reason and hangs its panel exactly the same way.
  const coords = useAnchoredPosition(triggerRef, open);
  const MENU_WIDTH = 240;

  return (
    <div onClick={(e) => e.stopPropagation()}>
      <button
        ref={triggerRef}
        onClick={() => setOpen(!open)}
        aria-label={t('fileManager.fileActions')}
        className="p-1.5 rounded hover:bg-bambu-dark transition-colors"
      >
        <MoreVertical className="w-4 h-4 text-bambu-gray" />
      </button>
      {open && createPortal(
        <>
          {/* not-a-modal: menu */}
          <div className="fixed inset-0 z-[55]" onClick={closeMenu} />
          <div
            style={{
              position: 'fixed',
              top: coords?.top,
              bottom: coords?.bottom,
              right: coords?.right ?? 0,
              maxHeight: coords?.maxHeight,
              overflowY: 'auto',
              width: MENU_WIDTH,
              visibility: coords ? 'visible' : 'hidden',
            }}
            className="z-[60] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 whitespace-nowrap"
          >
            {isPrintable(file) && (
              <>
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${hasPermission('printers:control') ? 'text-bambu-green hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                  onClick={() => { if (hasPermission('printers:control')) { onPrint(file); closeMenu(); } }}
                  disabled={!hasPermission('printers:control')}
                >
                  <Printer className="w-3.5 h-3.5" />
                  {t('common.print')}
                </button>
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${hasPermission('queue:create') ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                  onClick={() => { if (hasPermission('queue:create')) { onSchedule(file); closeMenu(); } }}
                  disabled={!hasPermission('queue:create')}
                >
                  <Clock className="w-3.5 h-3.5" />
                  {t('fileManager.schedulePrint')}
                </button>
              </>
            )}
            {/* WS-13 E13 C01: a one-off line from this file in an existing order — on a
                file the server can plan, and only with the right to change orders. */}
            {onAddToOrder && file.plan_eligible && hasPermission('orders:update') && (
              <>
                <div role="separator" className="my-1 border-t border-bambu-dark-tertiary" />
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onAddToOrder(file); closeMenu(); }}
                >
                  <FolderKanban className="w-3.5 h-3.5" />
                  {t('fileManager.addToOrder')}
                </button>
                <div role="separator" className="my-1 border-t border-bambu-dark-tertiary" />
              </>
            )}
            {/* ⚠️ The entry is no longer gated on the sidecar being enabled.
                With it off this is the desktop hand-off, which has always
                worked and simply had no way in from here. The two also need
                DIFFERENT permissions: slicing on the server writes a new
                library file (library:upload), while opening in a desktop app
                is a download (library:read). */}
            {offersSliceEntry(file, useSlicerApi, desktopSlicer) && (onSlice || onOpenInSlicer) && (
              <button
                className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${!sliceDisabled ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                onClick={() => {
                  if (sliceDisabled) return;
                  if (useSlicerApi) onSlice?.(file);
                  else onOpenInSlicer?.(file);
                  closeMenu();
                }}
                disabled={sliceDisabled}
                data-hint={sliceDisabled ? (useSlicerApi ? t('fileManager.noPermissionSlice') : t('fileManager.noPermissionDownload')) : undefined}
              >
                {useSlicerApi ? <Cog className="w-3.5 h-3.5" /> : <ExternalLink className="w-3.5 h-3.5" />}
                {useSlicerApi ? t('slice.action') : t('modelViewer.openInSlicer')}
              </button>
            )}
            {canAssembleFile(file) && onAssemble && hasPermission('library:upload') && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onAssemble(file); closeMenu(); }}
              >
                <LayoutGrid className="w-3.5 h-3.5" />
                {t('fileManager.assemble.action')}
              </button>
            )}
            {file.can_relayout && onRelayout && hasPermission('library:upload') && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onRelayout(file); closeMenu(); }}
              >
                <LayoutGrid className="w-3.5 h-3.5" />
                {t('fileManager.assemble.relayoutAction')}
              </button>
            )}
            {hasModelViewer(file) && (
              // No `library:read` branch, here or on Download below: nothing on
              // these paths asks for that legacy key (see the model card entry).
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onPreview3d(file); closeMenu(); }}
              >
                <Box className="w-3.5 h-3.5" />
                {t('fileManagerModal.threeView')}
              </button>
            )}
            {/* No permission branch, for the reason spelled out below for the
                model card: seeing the file listed is being allowed to read it,
                and the route checks the file itself. */}
            {onViewImage && isViewableImage(file) && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onViewImage(file); closeMenu(); }}
              >
                <Image className="w-3.5 h-3.5" />
                {t('fileManager.viewImage')}
              </button>
            )}
            {onViewPdf && isPdf(file) && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onViewPdf(file); closeMenu(); }}
              >
                <FileText className="w-3.5 h-3.5" />
                {t('fileManager.viewPdf')}
              </button>
            )}
            {/* ⚠️ `.3mf` only — the card lives in the 3MF's `Metadata/` and
                `Auxiliaries/`, and an STL has neither. `is3mf`, not
                `file_type === '3mf'`: a sliced `.gcode.3mf` is a 3MF and its
                `file_type` says `gcode`.
                ⚠️ **No `library:read` branch — dropping it fixed a LIVE bug,
                not dead code.** Both the listing and `GET /files/{id}/card`
                enforce `library:read_all` / `library:read_own`; the legacy
                `library:read` is a frontend gate nothing on this path asks
                for. A user holding only `library:read_own` therefore listed
                the files, could read every card the server would hand them, and
                found this entry greyed out. Reading the card needs exactly what
                LISTING the files needs, so the file type is the only question
                left here. */}
            {onModelCard && is3mf(file) && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onModelCard(file); closeMenu(); }}
              >
                <FileText className="w-3.5 h-3.5" />
                {t('fileManager.modelCard')}
              </button>
            )}
            {file.source_type === 'makerworld' && file.source_url && (
              <a
                href={file.source_url}
                target="_blank"
                rel="noopener noreferrer"
                onClick={closeMenu}
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
              >
                <MakerWorldIcon className="w-3.5 h-3.5 text-white" />
                {t('fileManager.source.openOriginal', { defaultValue: 'Open on MakerWorld' })}
              </a>
            )}
            {file.source_type === 'manyfold' && isHttpLink(file.source_url) && (
              <a
                href={file.source_url ?? undefined}
                target="_blank"
                rel="noopener noreferrer"
                onClick={closeMenu}
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
              >
                <ExternalLink className="w-3.5 h-3.5 text-white" />
                {t('fileManager.source.openManyfold')}
              </a>
            )}
            {/* Seeing the file listed is being allowed to read its details. */}
            {onDetails && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onDetails(file); closeMenu(); }}
              >
                <Info className="w-3.5 h-3.5" />
                {t('fileDetails.menu')}
              </button>
            )}
            {onNewVersion && takesVersion(file) && canModify('library', 'update', file.created_by_id) && (
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onNewVersion(file); closeMenu(); }}
              >
                <History className="w-3.5 h-3.5" />
                {t('versionMigration.actions.uploadNew')}
              </button>
            )}
            <button
              className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
              onClick={() => { onDownload(file.id); closeMenu(); }}
            >
              <Download className="w-3.5 h-3.5" />
              {t('common.download')}
            </button>
            <button
              className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
              onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onRename(file); closeMenu(); } }}
              disabled={!canModify('library', 'update', file.created_by_id)}
            >
              <Pencil className="w-3.5 h-3.5" />
              {t('common.rename')}
            </button>
            {onSwapDeclaration && (file.file_type === '3mf' || file.file_type === 'gcode') && (
              <button
                className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onSwapDeclaration(file); closeMenu(); } }}
                disabled={!canModify('library', 'update', file.created_by_id)}
              >
                <ShieldCheck className="w-3.5 h-3.5" />
                {t('swapDeclaration.menu')}
              </button>
            )}
            {/* Move and Tags — the two actions that used to exist only in the
                multi-select toolbar, so moving one file meant ticking its
                checkbox first. Same permission gate as Rename above, so a
                *_own user sees them on their own files only. */}
            {onMove && (
              <button
                className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onMove(file); closeMenu(); } }}
                disabled={!canModify('library', 'update', file.created_by_id)}
              >
                <MoveRight className="w-3.5 h-3.5" />
                {t('common.move')}
              </button>
            )}
            {onTags && (
              <button
                className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
                onClick={() => {
                  if (!canModify('library', 'update', file.created_by_id)) return;
                  // Anchored to the ROW, not the pointer: this menu is
                  // portal-rendered away from the row it belongs to, so the
                  // cursor is nowhere near the file being tagged.
                  onTags(file, anchorFrom(triggerRef.current, '[data-file-row]', 'row'));
                  closeMenu();
                }}
                disabled={!canModify('library', 'update', file.created_by_id)}
              >
                <TagIcon className="w-3.5 h-3.5" />
                {t('fileManager.tags.tagAction')}
              </button>
            )}
            <ThumbnailMenuEntry
              file={file}
              t={t}
              hasPermission={hasPermission}
              canModify={canModify}
              onGenerate={onGenerateThumbnail}
              onCancel={onCancelThumbnail}
              jobActive={thumbnailJobActive}
              close={closeMenu}
            />
            <button
              className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${canModify('library', 'delete', file.created_by_id) ? 'text-red-700 dark:text-red-400 hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'}`}
              onClick={() => { if (canModify('library', 'delete', file.created_by_id)) { onDelete(file.id); closeMenu(); } }}
              disabled={!canModify('library', 'delete', file.created_by_id)}
            >
              <Trash2 className="w-3.5 h-3.5" />
              {t('common.delete')}
            </button>
          </div>
        </>,
        document.body
      )}
    </div>
  );
}

function FileCard({ file, isSelected, onSelect, onOpenArchives, onDelete, onDownload, onAddToQueue, onPrint, onSlice, onAssemble, onRelayout, onOpenInSlicer, useSlicerApi, desktopSlicer, onPreview3d, onOpen, onViewImage, onViewPdf, onDetails, onNewVersion, onVersionLag, onModelCard, onRename, onSwapDeclaration, onLink, onGenerateThumbnail, onCancelThumbnail, thumbnailJobActive, onPlateGallery, onAddToOrder, onMove, dragProps, onTags, onTagClick, thumbnailVersion, isRegeneratingThumbnail, hasPermission, canModify, authEnabled, timeFormat, dateFormat, t }: FileCardProps) {
  // ⚠️ The two modes need different permissions: slicing through the sidecar
  // writes a new library file, while opening in a desktop slicer is a download.
  const sliceDisabled = useSlicerApi ? !hasPermission('library:upload') : !hasPermission('library:read');
  const canLink = canLinkFile(hasPermission, canModify, file.created_by_id);
  const [showActions, setShowActions] = useState(false);
  // Portal-rendered dropdown — the card root has `overflow-hidden` for the
  // thumbnail crop, which clips an absolute-positioned menu against the card
  // edge on narrow viewports. Coords are computed from the trigger button
  // and recalculated on scroll/resize to track the card's position.
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  // Every close hands the focus back to the trigger — the WAI-ARIA menu-button
  // contract, and what lets a dialog opened from an item return focus somewhere
  // real: useDialogFocus remembers `document.activeElement` when the dialog
  // opens, and by then this menu (and the item just clicked) is gone.
  const closeActions = () => {
    setShowActions(false);
    triggerRef.current?.focus();
  };
  // Placed by the same hook as every other "…" menu. This card used to carry
  // its own copy that opened above past 120 px of room, so a seven-entry menu
  // near the top of the screen ran off the top edge and lost its first entry —
  // Slice, on an STL (upstream #2846).
  const coords = useAnchoredPosition(triggerRef, showActions);
  const [showPlateObjects, setShowPlateObjects] = useState(false);
  // Which plate the card is showing (vault 60-specs/library-multiplate-card-spec 5).
  // A POSITION, not a plate index - the slices are what the row carries. Reset
  // when the card is reused for another file.
  const [current, setCurrent] = useState(0);
  useEffect(() => {
    setCurrent(0);
  }, [file.id]);
  const slices = plateSlices(file);
  const plate = plateAt(file, current);
  const figures = figuresAt(file, current);
  const thumbUrl = plateThumbnailUrl(file, current, thumbnailVersion);

  return (
    <div
      data-file-card
      {...openHandlers(file, onOpen)}
      {...dragProps}
      className={`group relative bg-bambu-dark-secondary rounded-lg border transition-all overflow-hidden focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green ${
        isSelected
          ? 'border-bambu-green ring-1 ring-bambu-green'
          : 'border-bambu-dark-tertiary hover:border-bambu-green/50'
      }`}
    >
      {/* Thumbnail */}
      <div className="relative aspect-square bg-bambu-dark flex items-center justify-center overflow-hidden">
        {thumbUrl ? (
          <QueuedImg
            src={thumbUrl}
            alt={plate ? t('fileManager.plateOf', { index: plate.index, count: slices.length }) : file.filename}
            className="w-full h-full object-contain"
          />
        ) : (
          <FileBox className="w-12 h-12 text-bambu-gray/30" />
        )}
        {/* Plate carousel (spec 5): arrows and a counter, no dots - a
            twelve-plate MakerWorld file would drown the card in them. z-20
            keeps them under the regen overlay's z-30. The counter sits
            right of the top-left selection checkbox: tags own top-right, the gallery and notes buttons own
            bottom-left, the actions trigger owns bottom-right. */}
        {slices.length > 1 && (
          <>
            <button
              type="button"
              aria-label={t('fileManager.previousPlate')}
              onClick={(e) => { e.stopPropagation(); setCurrent((c) => step(c, slices.length, -1)); }}
              className={`absolute left-1 top-1/2 -translate-y-1/2 z-20 p-1 rounded-full bg-black/60 hover:bg-black/80 text-white transition-opacity can-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100`}
            >
              <ChevronLeft className="w-4 h-4" />
            </button>
            <button
              type="button"
              aria-label={t('fileManager.nextPlate')}
              onClick={(e) => { e.stopPropagation(); setCurrent((c) => step(c, slices.length, 1)); }}
              className={`absolute right-1 top-1/2 -translate-y-1/2 z-20 p-1 rounded-full bg-black/60 hover:bg-black/80 text-white transition-opacity can-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100`}
            >
              <ChevronRight className="w-4 h-4" />
            </button>
            <span
              data-testid="plate-counter"
              data-hint={plate ? t('fileManager.plateOf', { index: plate.index, count: slices.length }) : undefined}
              className="absolute top-2 left-9 z-20 px-1.5 py-0.5 rounded bg-black/60 text-[11px] text-white tabular-nums"
            >
              {current + 1}/{slices.length}
            </span>
          </>
        )}
        {/* Regen overlay — covers the thumbnail with a translucent backdrop
            + spinner so the operator gets visible feedback that the menu
            action took effect (without it the regen ran silently in the
            background). Render takes precedence over badges/buttons via
            z-30 so they're not click-target-able mid-regen. */}
        {isRegeneratingThumbnail && (
          <div className="absolute inset-0 z-30 flex flex-col items-center justify-center gap-2 bg-bambu-dark/70 backdrop-blur-sm pointer-events-none">
            <Loader2 className="w-6 h-6 text-bambu-green animate-spin" />
            <span className="text-xs text-white font-medium">
              {thumbnailJobActive
                ? t('fileManager.stepThumbnail.inBackground')
                : t('fileManager.regeneratingThumbnail', { defaultValue: 'Regenerating…' })}
            </span>
          </div>
        )}
        {/* Composite badge row — driven by ``file_tags`` (m036). The
            backend computes the list at every write site so this just
            renders. Provenance (MakerWorld) ships as the orange ``MW``
            chip inside FileTagBadges; the click-to-open-original action
            lives in the three-dots menu. */}
        <div className={`absolute top-2 right-2 flex items-center gap-1 ${slices.length > 1 ? 'max-w-[calc(100%-6rem)]' : ''}`}>
          <FileTagBadges tags={file.file_tags} compact />
        </div>
        {/* Plate-gallery overlay — sits directly above the notes button.
            Only multi-plate sliced 3MFs render it; opens the modal handled
            by FileManagerPage so the same dialog instance is shared with
            the list-mode action button. */}
        {isMultiPlate(file) && onPlateGallery && (
          <div className="absolute bottom-8 left-2" onClick={(e) => e.stopPropagation()}>
            <div className="relative inline-block">
              <button
                onClick={() => onPlateGallery(file, plate?.index)}
                className="rounded-md bg-bambu-dark/80 backdrop-blur text-bambu-gray hover:text-bambu-green hover:bg-bambu-dark transition-colors flex items-center"
                aria-label={t('fileManager.plateGallery')} data-hint={t('fileManager.plateGallery')}
              >
                <Layers className="w-5 h-5" />
              </button>
            </div>
          </div>
        )}
        {/* Notes overlay - bottom-left corner */}
        <div className="absolute bottom-1 left-2 flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          <LibraryFileNotesButton fileId={file.id} initialCount={file.notes_count} variant="overlay" />
          <LibraryFileMarks
            file={file}
            variant="overlay"
            onPhotos={onDetails ? () => onDetails(file) : undefined}
            onVersionLag={onVersionLag ? () => onVersionLag(file) : undefined}
          />
        </div>
        {/* Product link overlay - bottom-right, same height as notes */}
        {onLink && (
          <div className="absolute bottom-2 right-2" onClick={(e) => e.stopPropagation()}>
            {file.product_ids.length > 0 ? (
              <LinkedMark
                onManage={canLink ? () => onLink(file) : undefined}
                className="rounded-md bg-blue-500/85 backdrop-blur text-white flex items-center gap-1 px-1.5 py-1"
                manageClassName="hover:bg-blue-500 transition-colors"
                title={t(canLink ? 'fileManager.linkedToNProducts' : 'fileManager.linkedToNProductsReadOnly', {
                  count: file.product_ids.length,
                })}
              >
                <Link2 className="w-5 h-5" />
                <Briefcase className="w-4 h-4" />
                {file.product_ids.length > 1 && (
                  <span className="text-[10px] font-semibold">×{file.product_ids.length}</span>
                )}
              </LinkedMark>
            ) : canLink ? (
              <button
                onClick={() => onLink(file)}
                className="rounded-md bg-bambu-dark/80 backdrop-blur text-bambu-gray hover:text-bambu-green hover:bg-bambu-dark transition-colors flex items-center p-1 can-hover:opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
                aria-label={t('fileManager.linkToProducts')} data-hint={t('fileManager.linkToProducts')}
              >
                <Link2 className="w-5 h-5" />
              </button>
            ) : null}
          </div>
        )}
      </div>

      {/* Info */}
      <div className="p-3">
        <h3 className="text-sm font-medium text-white truncate">
          <button
            type="button"
            onClick={(e) => { e.stopPropagation(); onOpenArchives(file); }}
            data-hint={t('fileManager.viewPrintsOf', { name: file.print_name || file.filename })}
            className="block w-full truncate text-left hover:text-bambu-green hover:underline transition-colors cursor-pointer"
          >
            {file.print_name || file.filename}
          </button>
        </h3>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-1 text-xs text-bambu-gray">
          <span className="shrink-0 whitespace-nowrap">{formatFileSize(file.file_size)}</span>
          {file.sliced_for_model && (
            <span className="flex min-w-0 max-w-full items-center gap-1" data-hint={file.sliced_for_model}>
              <Printer className="w-3 h-3 shrink-0" />
              <span className="truncate">{file.sliced_for_model}</span>
            </span>
          )}
          {figures.print_time_seconds ? (
            <span className="flex shrink-0 items-center gap-1 whitespace-nowrap">
              <Clock className="w-3 h-3" />
              {formatDuration(figures.print_time_seconds)}
            </span>
          ) : null}
        </div>
        {(figures.filament_types.length > 0 || (figures.filament_used_grams ?? 0) > 0 || (figures.object_count ?? 0) > 0 || file.print_count > 0) && (
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1 mt-1 text-xs text-bambu-gray">
            {/* The plate's filament types, plus-joined (spec 5): shown for a
                single-plate file too - it never said what it prints with. */}
            {figures.filament_types.length > 0 && (
              <span className="min-w-0 max-w-full truncate" data-hint={t('fileManager.materials')} data-testid="plate-materials">
                {formatMaterials(figures.filament_types)}
              </span>
            )}
            {figures.filament_used_grams != null && figures.filament_used_grams > 0 && (
              <span className="flex shrink-0 items-center gap-1 whitespace-nowrap">
                <Package className="w-3 h-3" />
                {figures.filament_used_grams.toFixed(1)}g
              </span>
            )}
            {figures.object_count != null && figures.object_count > 0 && (
              <span className="flex shrink-0 items-center gap-1">
                {/* The count itself opens the preview — no extra icon button to
                    crowd the card. stopPropagation is load-bearing: the card
                    itself is a selection target. */}
                <button
                  type="button"
                  onClick={(e) => { e.stopPropagation(); setShowPlateObjects(true); }}
                  className="flex items-center gap-1 hover:text-bambu-green transition-colors"
                  data-hint={t('library.plateObjects.open')}
                >
                  <Box className="w-3 h-3" />
                  {figures.object_count}
                </button>
                {/* Icon-only: most sliced files support skipping, so a text badge
                    on every card would be noise. Absence is the signal. */}
                {file.skip_objects_supported && (
                  <SkipObjectsIcon className="w-3 h-3 text-bambu-green/70" />
                )}
              </span>
            )}
            {/* How many times this file actually finished a print. The count
                itself is the button, exactly like the object count beside it,
                and it opens the same archive view the filename above already
                opens — this is the label that affordance never had. Nothing is
                drawn at zero: most of a library is unprinted, and a badge on
                nearly every card would be noise. */}
            {file.print_count > 0 && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); onOpenArchives(file); }}
                aria-label={t('fileManager.printedTimes', { count: file.print_count })}
                data-hint={t('fileManager.printedTimes', { count: file.print_count })}
                className="flex shrink-0 items-center gap-1 hover:text-bambu-green transition-colors"
              >
                <History className="w-3 h-3" />
                {file.print_count}
              </button>
            )}
          </div>
        )}
        <div className="mt-2 text-xs text-bambu-gray truncate">
          {formatDateTime(fileActivityAt(file), timeFormat, dateFormat)}
        </div>
        {authEnabled && file.created_by_username && (
          <div className="mt-0.5 text-xs text-bambu-gray flex items-center gap-1">
            <User className="w-3 h-3" />
            {file.created_by_username}
          </div>
        )}
        {/* #1268 — user-authored tag chips (green). DISTINCT from the
            computed FileTagBadges overlay on the thumbnail. Click toggles
            the tag in the cross-cutting filter rail; stopPropagation keeps
            the click off card selection. */}
        {(file.tags ?? []).length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1" onClick={(e) => e.stopPropagation()}>
            {(file.tags ?? []).map((tag) => (
              <button
                key={tag.id}
                type="button"
                onClick={() => onTagClick?.(tag.id)}
                className="text-[11px] px-1.5 py-0.5 rounded-full bg-bambu-green/15 text-bambu-green border border-bambu-green/30 hover:bg-bambu-green/25 transition-colors max-w-full truncate"
                data-hint={tag.name}
              >
                {tag.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* Actions - hover-revealed with a mouse, always there without one (upstream #2865) */}
      <div className="absolute bottom-2 right-2 transition-opacity can-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100" onClick={(e) => e.stopPropagation()}>
        <button
          ref={triggerRef}
          onClick={() => setShowActions(!showActions)}
          aria-label={t('fileManager.fileActions')}
          className="p-1.5 rounded bg-bambu-dark-secondary/90 hover:bg-bambu-dark-tertiary"
        >
          <MoreVertical className="w-4 h-4 text-bambu-gray" />
        </button>
        {showActions && createPortal(
          <>
            {/* not-a-modal: menu */}
            <div className="fixed inset-0 z-[55]" onClick={closeActions} />
            <div
              style={{
                position: 'fixed',
                top: coords?.top,
                bottom: coords?.bottom,
                right: coords?.right ?? 0,
                maxHeight: coords?.maxHeight,
                overflowY: 'auto',
                visibility: coords ? 'visible' : 'hidden',
              }}
              className="z-[60] bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg shadow-xl py-1 whitespace-nowrap w-max max-w-[calc(100vw-16px)]"
              onClick={(e) => e.stopPropagation()}
            >
              {onPrint && isPrintable(file) && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    hasPermission('printers:control') ? 'text-bambu-green hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (hasPermission('printers:control')) { onPrint(file); closeActions(); } }}
                  disabled={!hasPermission('printers:control')}
                  data-hint={!hasPermission('printers:control') ? t('fileManager.noPermissionPrint') : undefined}
                >
                  <Printer className="w-3.5 h-3.5" />
                  {t('common.print')}
                </button>
              )}
              {onAddToQueue && isPrintable(file) && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    hasPermission('queue:create') ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (hasPermission('queue:create')) { onAddToQueue(file.id); closeActions(); } }}
                  disabled={!hasPermission('queue:create')}
                  data-hint={!hasPermission('queue:create') ? t('fileManager.noPermissionAddToQueue') : undefined}
                >
                  <Clock className="w-3.5 h-3.5" />
                  {t('fileManager.schedulePrint')}
                </button>
              )}
              {/* WS-13 E13 C01 — see the list row's menu. */}
              {onAddToOrder && file.plan_eligible && hasPermission('orders:update') && (
                <>
                  <div role="separator" className="my-1 border-t border-bambu-dark-tertiary" />
                  <button
                    className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                    onClick={() => { onAddToOrder(file); closeActions(); }}
                  >
                    <FolderKanban className="w-3.5 h-3.5" />
                    {t('fileManager.addToOrder')}
                  </button>
                  <div role="separator" className="my-1 border-t border-bambu-dark-tertiary" />
                </>
              )}
              {/* See the note on the sibling menu above: not gated on the
                  sidecar, and the two modes need different permissions. */}
              {offersSliceEntry(file, useSlicerApi, desktopSlicer) && (onSlice || onOpenInSlicer) && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    !sliceDisabled ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => {
                    if (sliceDisabled) return;
                    if (useSlicerApi) onSlice?.(file);
                    else onOpenInSlicer?.(file);
                    closeActions();
                  }}
                  disabled={sliceDisabled}
                  data-hint={sliceDisabled ? (useSlicerApi ? t('fileManager.noPermissionSlice') : t('fileManager.noPermissionDownload')) : undefined}
                >
                  {useSlicerApi ? <Cog className="w-3.5 h-3.5" /> : <ExternalLink className="w-3.5 h-3.5" />}
                  {useSlicerApi ? t('slice.action') : t('modelViewer.openInSlicer')}
                </button>
              )}
              {canAssembleFile(file) && onAssemble && hasPermission('library:upload') && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onAssemble(file); closeActions(); }}
                >
                  <LayoutGrid className="w-3.5 h-3.5" />
                  {t('fileManager.assemble.action')}
                </button>
              )}
              {file.can_relayout && onRelayout && hasPermission('library:upload') && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onRelayout(file); closeActions(); }}
                >
                  <LayoutGrid className="w-3.5 h-3.5" />
                  {t('fileManager.assemble.relayoutAction')}
                </button>
              )}
              {onPreview3d && hasModelViewer(file) && (
                // No `library:read` branch, here or on Download below: nothing
                // on these paths asks for that legacy key (see the model card entry).
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onPreview3d(file); closeActions(); }}
                >
                  <Box className="w-3.5 h-3.5" />
                  {t('fileManagerModal.threeView')}
                </button>
              )}
              {onViewImage && isViewableImage(file) && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onViewImage(file); closeActions(); }}
                >
                  <Image className="w-3.5 h-3.5" />
                  {t('fileManager.viewImage')}
                </button>
              )}
              {onViewPdf && isPdf(file) && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onViewPdf(file); closeActions(); }}
                >
                  <FileText className="w-3.5 h-3.5" />
                  {t('fileManager.viewPdf')}
                </button>
              )}
              {/* ⚠️ `.3mf` only — the card lives in the 3MF's `Metadata/` and
                  `Auxiliaries/`, and an STL has neither. `is3mf`, not
                  `file_type === '3mf'`: a sliced `.gcode.3mf` is a 3MF and its
                  `file_type` says `gcode`.
                  ⚠️ **No `library:read` branch — dropping it fixed a LIVE bug,
                  not dead code.** Both the listing and `GET /files/{id}/card`
                  enforce `library:read_all` / `library:read_own`; the legacy
                  `library:read` is a frontend gate nothing on this path asks
                  for. A user holding only `library:read_own` therefore listed
                  the files, could read every card the server would hand them,
                  and found this entry greyed out. Reading the card needs exactly
                  what LISTING the files needs, so the file type is the only
                  question left here. */}
              {onModelCard && is3mf(file) && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onModelCard(file); closeActions(); }}
                >
                  <FileText className="w-3.5 h-3.5" />
                  {t('fileManager.modelCard')}
                </button>
              )}
              {file.source_type === 'makerworld' && file.source_url && (
                <a
                  href={file.source_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={closeActions}
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                >
                  <MakerWorldIcon className="w-3.5 h-3.5 text-white" />
                  {t('fileManager.source.openOriginal', { defaultValue: 'Open on MakerWorld' })}
                </a>
              )}
              {file.source_type === 'manyfold' && isHttpLink(file.source_url) && (
                <a
                  href={file.source_url ?? undefined}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={closeActions}
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                >
                  <ExternalLink className="w-3.5 h-3.5 text-white" />
                  {t('fileManager.source.openManyfold')}
                </a>
              )}
              {onDetails && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onDetails(file); closeActions(); }}
                >
                  <Info className="w-3.5 h-3.5" />
                  {t('fileDetails.menu')}
                </button>
              )}
              {onNewVersion && takesVersion(file) && canModify('library', 'update', file.created_by_id) && (
                <button
                  className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                  onClick={() => { onNewVersion(file); closeActions(); }}
                >
                  <History className="w-3.5 h-3.5" />
                  {t('versionMigration.actions.uploadNew')}
                </button>
              )}
              <button
                className="w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 text-white hover:bg-bambu-dark"
                onClick={() => { onDownload(file.id); closeActions(); }}
              >
                <Download className="w-3.5 h-3.5" />
                {t('common.download')}
              </button>
              {onRename && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onRename(file); closeActions(); } }}
                  disabled={!canModify('library', 'update', file.created_by_id)}
                  data-hint={!canModify('library', 'update', file.created_by_id) ? t('fileManager.noPermissionRenameFile') : undefined}
                >
                  <Pencil className="w-3.5 h-3.5" />
                  {t('common.rename')}
                </button>
              )}
              {onSwapDeclaration && (file.file_type === '3mf' || file.file_type === 'gcode') && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onSwapDeclaration(file); closeActions(); } }}
                  disabled={!canModify('library', 'update', file.created_by_id)}
                >
                  <ShieldCheck className="w-3.5 h-3.5" />
                  {t('swapDeclaration.menu')}
                </button>
              )}
              {/* Move and Tags — same pair as the list menu, same gate. */}
              {onMove && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => { if (canModify('library', 'update', file.created_by_id)) { onMove(file); closeActions(); } }}
                  disabled={!canModify('library', 'update', file.created_by_id)}
                >
                  <MoveRight className="w-3.5 h-3.5" />
                  {t('common.move')}
                </button>
              )}
              {onTags && (
                <button
                  className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                    canModify('library', 'update', file.created_by_id) ? 'text-white hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                  }`}
                  onClick={() => {
                    if (!canModify('library', 'update', file.created_by_id)) return;
                    onTags(file, anchorFrom(triggerRef.current, '[data-file-card]', 'card'));
                    closeActions();
                  }}
                  disabled={!canModify('library', 'update', file.created_by_id)}
                >
                  <TagIcon className="w-3.5 h-3.5" />
                  {t('fileManager.tags.tagAction')}
                </button>
              )}
              {onGenerateThumbnail && (
                <ThumbnailMenuEntry
                  file={file}
                  t={t}
                  hasPermission={hasPermission}
                  canModify={canModify}
                  onGenerate={onGenerateThumbnail}
                  onCancel={onCancelThumbnail}
                  jobActive={thumbnailJobActive}
                  close={closeActions}
                />
              )}
              <button
                className={`w-full px-3 py-1.5 text-left text-sm flex items-center gap-2 ${
                  canModify('library', 'delete', file.created_by_id) ? 'text-red-700 dark:text-red-400 hover:bg-bambu-dark' : 'text-bambu-gray cursor-not-allowed'
                }`}
                onClick={() => { if (canModify('library', 'delete', file.created_by_id)) { onDelete(file.id); closeActions(); } }}
                disabled={!canModify('library', 'delete', file.created_by_id)}
                data-hint={!canModify('library', 'delete', file.created_by_id) ? t('fileManager.noPermissionDeleteFile') : undefined}
              >
                <Trash2 className="w-3.5 h-3.5" />
                {t('common.delete')}
              </button>
            </div>
          </>,
          document.body
        )}
      </div>

      {/* Selection checkbox - the only select affordance (a plain card click
          no longer toggles selection). Always visible on mobile, hover on
          desktop. stopPropagation keeps the click off the card body. */}
      <button
        type="button"
        data-select-file
        onClick={(e) => { e.stopPropagation(); onSelect(file.id); }}
        aria-pressed={isSelected}
        aria-label={t('fileManager.selectFile', { defaultValue: 'Select file' })}
        className={`absolute top-2 left-2 w-5 h-5 rounded border-2 flex items-center justify-center transition-all cursor-pointer ${
          isSelected
            ? 'bg-bambu-green border-bambu-green'
            : 'border-white/30 bg-black/30 can-hover:opacity-0 group-hover:opacity-100 group-focus-within:opacity-100'
        }`}
      >
        {isSelected && <Check className="w-3 h-3 text-black" strokeWidth={3} />}
      </button>
      {/* Sibling of the card body, NOT of the hover-revealed action cluster:
          that wrapper is hidden until the card is hovered, so a modal nested
          inside it would vanish the moment the pointer left the card. */}
      {showPlateObjects && (
        <PlateObjectsPreviewModal
          source="library"
          id={file.id}
          initialPlate={plate?.index}
          isOpen
          onClose={() => setShowPlateObjects(false)}
        />
      )}
    </div>
  );
}

export function FileManagerPage() {
  const [previewTarget, setPreviewTarget] = useState<{ id: number; plate?: number } | null>(null);
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { showToast } = useToast();
  const { hasPermission, hasAnyPermission, canModify, authEnabled } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();

  // Read folder ID from URL query parameter
  const folderIdFromUrl = searchParams.get('folder');
  const initialFolderId = folderIdFromUrl ? parseInt(folderIdFromUrl, 10) : null;

  // State
  const [selectedFolderId, setSelectedFolderId] = useState<number | null>(initialFolderId);
  // Which top-level pseudo-view the sidebar shows when no specific folder is
  // selected: "internal" = files in BamDude's managed storage, "external" =
  // combined view across every linked external folder (#1621). Per-folder
  // selection bypasses this (selectedFolderId !== null disables the filter).
  const [topLevelView, setTopLevelView] = useState<'internal' | 'external'>('internal');
  // The selection the address names — written there when «Add to order…» leaves for
  // an order, so Back lands on the same place (WS-13 E13 C03).
  const [selectedFiles, setSelectedFiles] = useState<number[]>(() =>
    (searchParams.get('selected') ?? '')
      .split(',')
      .map(Number)
      .filter((id) => Number.isInteger(id) && id > 0),
  );
  const [showNewFolderModal, setShowNewFolderModal] = useState(false);
  const [showExternalFolderModal, setShowExternalFolderModal] = useState(false);
  const [showMoveModal, setShowMoveModal] = useState(false);
  // Single-file Move and Tags, reachable from the ⋮ menu without first ticking
  // a checkbox. `moveFile` reuses MoveFilesModal with a one-id list.
  const [moveFile, setMoveFile] = useState<LibraryFileListItem | null>(null);
  const [tagsPopover, setTagsPopover] = useState<{ file: LibraryFileListItem; anchor: TagsPopoverAnchor } | null>(null);
  const [showUploadModal, setShowUploadModal] = useState(false);
  const [mobileSearchOpen, setMobileSearchOpen] = useState(false);
  const [mobileFiltersOpen, setMobileFiltersOpen] = useState(false);
  const [mobileMenuEpoch, setMobileMenuEpoch] = useState(0);
  const libraryToolbarRef = useRef<HTMLDivElement>(null);
  const toolbarDialogOrigin = useRef<string | null>(null);
  const mobileSearchId = useId();
  const mobileFiltersId = useId();
  const mobileTagsId = useId();
  const searchInputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (mobileSearchOpen) searchInputRef.current?.focus();
  }, [mobileSearchOpen]);
  useEffect(() => {
    // Retire a portalled menu when its mobile trigger disappears on rotation.
    const query = window.matchMedia('(min-width: 40rem)');
    const closeMenu = () => setMobileMenuEpoch((epoch) => epoch + 1);
    query.addEventListener('change', closeMenu);
    return () => query.removeEventListener('change', closeMenu);
  }, []);
  const [droppedFiles, setDroppedFiles] = useState<File[]>([]);
  const [isPageDragging, setIsPageDragging] = useState(false);
  const dragCounterRef = useRef(0);
  const [showPurgeModal, setShowPurgeModal] = useState(false);
  const [linkFolder, setLinkFolder] = useState<LibraryFolderTree | null>(null);
  const [moveFolderTarget, setMoveFolderTarget] = useState<LibraryFolderTree | null>(null);
  // Which branches of the folder tree are open, by folder id — here rather than in
  // each row, so a folder moved elsewhere in the tree keeps its branch as it was.
  const [expandedOverrides, setExpandedOverrides] = useState<Record<number, boolean>>({});
  const setFolderExpanded = useCallback((folderId: number, expanded: boolean) => {
    setExpandedOverrides((prev) => (prev[folderId] === expanded ? prev : { ...prev, [folderId]: expanded }));
  }, []);
  const [linkFile, setLinkFile] = useState<LibraryFileListItem | null>(null);
  const [deleteConfirm, setDeleteConfirm] = useState<{ type: 'file' | 'folder' | 'bulk'; id: number; count?: number } | null>(null);
  const [printFile, setPrintFile] = useState<LibraryFileListItem | null>(null);
  const [printMultiFile, setPrintMultiFile] = useState<LibraryFileListItem | null>(null);
  // The files still to be scheduled, in the order they were selected. Every
  // Schedule-print goes through QueueSequencer — one group at a time, and the
  // group's answer carried onto the files it stands for. ⚠️ Even ONE entry: a
  // single multi-plate file is a group of plates, so its dialog opens with all
  // of them ticked and wearing a group badge, and answering it queues one item
  // per plate. `fromSelection` says whether
  // the run may write back to the selection when it ends — a run started from
  // one file's ⋮ menu must not touch what happens to be ticked.
  const [queueSequence, setQueueSequence] = useState<
    { files: LibraryFileListItem[]; fromSelection: boolean } | null
  >(null);
  // The library wizard's file set — «Розрахувати». Just the ids: the modal
  // re-fetches everything it needs about them from `parts-preview`.
  const [planFiles, setPlanFiles] = useState<number[] | null>(null);
  const [assembleMode, setAssembleMode] = useState<AssembleMode | null>(null);
  // Only what the Slice dialog needs of a file: a row hands over itself, the
  // "Assemble project" summary a file it has just written.
  const [sliceFile, setSliceFile] = useState<Pick<LibraryFileListItem, 'id' | 'filename' | 'can_relayout'> | null>(null);
  const [renameItem, setRenameItem] = useState<{ type: 'file' | 'folder'; id: number; name: string } | null>(null);
  const [swapDeclarationFile, setSwapDeclarationFile] = useState<LibraryFileListItem | null>(null);
  const [thumbnailVersions, setThumbnailVersions] = useState<Record<number, number>>({});
  const [viewerFile, setViewerFile] = useState<LibraryFileListItem | null>(null);
  const [imageFile, setImageFile] = useState<LibraryFileListItem | null>(null);
  const [pdfFile, setPdfFile] = useState<LibraryFileListItem | null>(null);
  const [detailsFile, setDetailsFile] = useState<LibraryFileListItem | null>(null);
  // A file's new version from its menu, and the wizard its version-lag mark opens.
  const [newVersionFile, setNewVersionFile] = useState<LibraryFileListItem | null>(null);
  const [migrationFile, setMigrationFile] = useState<LibraryFileListItem | null>(null);
  // Per-plate gallery modal — opened from list-mode "plates" button. Null when closed.
  // «Add to order…» (WS-13 E13 C): the file — and the gallery's plate — the dialog opens on.
  const [addToOrderTarget, setAddToOrderTarget] = useState<{ file: LibraryFileListItem; plateIndex: number | null } | null>(
    null,
  );
  const [galleryTarget, setGalleryTarget] = useState<{ file: LibraryFileListItem; plateIndex?: number } | null>(
    null,
  );
  // The list row's popup (vault 60-specs/library-multiplate-card-spec 6): the
  // grid card, in a modal, for ANY file. Held by id and resolved against the
  // live list on render, so a rename or a refetch shows through and a deleted
  // file closes it rather than lingering.
  const [cardPopupId, setCardPopupId] = useState<number | null>(null);
  const cardPopupHeadingId = useId();
  // Model card of one library 3MF — what the file says about itself. Read-only:
  // a library file is somebody's source of truth and BamDude never writes into
  // one; the card leads to a PRODUCT instead, which is database data.
  const [modelCardFile, setModelCardFile] = useState<LibraryFileListItem | null>(null);

  // #1268 — user-authored tags (SYSTEM C). Completely separate from the
  // computed-tag chip-row `filterTags` (SYSTEM B) above: this drives a
  // server-side cross-cutting AND filter, a catalog CRUD modal, and a
  // bulk-tag picker. `selectedTagIds` are tag row ids, not tag strings.
  const [showTagsModal, setShowTagsModal] = useState(false);
  const [showBulkTagsModal, setShowBulkTagsModal] = useState(false);
  useEffect(() => {
    if (showNewFolderModal || showExternalFolderModal || showTagsModal || showPurgeModal) return;
    const origin = toolbarDialogOrigin.current;
    if (!origin) return;
    toolbarDialogOrigin.current = null;
    // Resolve after modal-stack cleanup, against the CURRENT toolbar. Rotation
    // remounts the mobile menu, so the modal's original DOM opener may be gone.
    queueMicrotask(() => {
      const toolbar = libraryToolbarRef.current;
      if (!toolbar || document.querySelector('[aria-modal="true"]')) return;
      const desktop = window.matchMedia('(min-width: 40rem)').matches;
      const target = toolbar.querySelector<HTMLElement>(desktop
        ? `[data-library-action="${origin}"]` : '[data-testid="library-mobile-actions"]');
      const button = target?.matches('button') ? target : target?.querySelector<HTMLElement>('button');
      button?.focus();
    });
  }, [showNewFolderModal, showExternalFolderModal, showTagsModal, showPurgeModal]);
  const [selectedTagIds, setSelectedTagIds] = useState<number[]>([]);

  const [viewMode, setViewMode] = usePersistedState<LibraryView>('library-view-mode', 'grid', parseLibraryView);
  const columnsView = viewMode === 'columns';
  // The address names the open folder in EVERY view — one source of truth, so
  // a reload or a copied link opens the folder on screen and never one an
  // earlier view left there. The columns ARE the path to that folder, so there
  // each step is a step of the browser's history (Back walks the path); in the
  // other views a folder click replaces the address and Back leaves the page,
  // as it always did.
  const columnsViewRef = useRef(columnsView);
  useEffect(() => {
    columnsViewRef.current = columnsView;
  }, [columnsView]);
  const writeFolderToUrl = useCallback(
    (folderId: number | null, replace: boolean) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (folderId == null) next.delete('folder');
          else next.set('folder', String(folderId));
          // Another folder is another list: its page and its ticks are not this one's.
          next.delete('page');
          next.delete('selected');
          return next;
        },
        { replace },
      );
    },
    [setSearchParams],
  );
  /** Open a folder (`null` = the top level) from any door of the page. */
  const selectFolder = useCallback(
    (folderId: number | null) => {
      setSelectedFolderId(folderId);
      writeFolderToUrl(folderId, !columnsViewRef.current);
    },
    [writeFolderToUrl],
  );
  const changeViewMode = (mode: LibraryView) => {
    setViewMode(mode);
  };
  // What the columns have loaded — the files the bulk bar acts on in that view.
  const [columnFiles, setColumnFiles] = useState<LibraryFileListItem[]>([]);
  const [wrapFolderNames, setWrapFolderNames] = useState(() => {
    return localStorage.getItem('library-wrap-folders') === 'true';
  });
  const [expandFoldersByDefault, setExpandFoldersByDefault] = useState(() => {
    // A missing value gets the new compact default (everything collapsed).
    // Keep an explicit legacy "false": that meant the person deliberately
    // chose the old "expand all" mode.
    return localStorage.getItem('library-collapse-folders') === 'false';
  });
  // Folder tree sort (#1770). 'activity' = most recent file activity inside
  // the folder first. Persisted independently from the file-side sort so each
  // can be tuned to taste.
  const [folderSortField, setFolderSortField] = useState<'name' | 'activity'>(() =>
    localStorage.getItem('library-folder-sort-field') === 'activity' ? 'activity' : 'name',
  );
  const [folderSortDirection, setFolderSortDirection] = useState<'asc' | 'desc'>(() =>
    localStorage.getItem('library-folder-sort-direction') === 'desc' ? 'desc' : 'asc',
  );

  // Resizable sidebar state
  const [sidebarWidth, setSidebarWidth] = useState(() => {
    const saved = localStorage.getItem('library-sidebar-width');
    return saved ? parseInt(saved, 10) : 256; // Default w-64 = 256px
  });
  const [isResizing, setIsResizing] = useState(false);
  const sidebarRef = useRef<HTMLDivElement>(null);

  // Handle sidebar resize
  useEffect(() => {
    if (!isResizing) return;

    // Prevent text selection during resize
    document.body.style.userSelect = 'none';
    document.body.style.cursor = 'col-resize';

    const handleMouseMove = (e: MouseEvent) => {
      if (!sidebarRef.current) return;
      const containerRect = sidebarRef.current.parentElement?.getBoundingClientRect();
      if (!containerRect) return;
      // Calculate new width based on mouse position relative to container
      const newWidth = e.clientX - containerRect.left;
      // Clamp between 200px and 500px
      const clampedWidth = Math.min(500, Math.max(200, newWidth));
      setSidebarWidth(clampedWidth);
    };

    const handleMouseUp = () => {
      setIsResizing(false);
      document.body.style.userSelect = '';
      document.body.style.cursor = '';
      // Save to localStorage
      localStorage.setItem('library-sidebar-width', String(sidebarWidth));
    };

    document.addEventListener('mousemove', handleMouseMove);
    document.addEventListener('mouseup', handleMouseUp);

    return () => {
      document.removeEventListener('mousemove', handleMouseMove);
      document.removeEventListener('mouseup', handleMouseUp);
      document.body.style.userSelect = '';
      document.body.style.cursor = '';
    };
  }, [isResizing, sidebarWidth]);

  // Filter and sort state (persist sort preferences to localStorage)
  const [searchQuery, setSearchQuery] = useState('');
  // The search value now goes to the server as `q` (task 1) — debounced so
  // an undebounced value doesn't fire one request per keystroke.
  const debouncedSearchQuery = useDebouncedValue(searchQuery, 300);
  // Search is global by default. Scope is transient so a hidden folder
  // restriction never leaks into a later, unrelated search.
  const [searchCurrentFolder, setSearchCurrentFolder] = useState(false);
  useEffect(() => {
    if (!searchQuery.trim()) {
      setSearchCurrentFolder(false);
    }
  }, [searchQuery]);
  const [filterType, setFilterType] = useState<string>('all');
  // Deliberately NOT persisted, unlike the grid/list view mode: this is a
  // question, not a preference. Restored silently it would show a partial
  // library on the next visit with nothing on screen explaining why.
  const [unprintedOnly, setUnprintedOnly] = useState(false);
  // `filterTags` used to live here: a client-side AND-predicate over the
  // computed badges, persisted to localStorage. Both kinds of tag are rows in
  // one catalog since m128, so `selectedTagIds` below now carries them all and
  // the server does the filtering. The stale `library-filter-tags` key is left
  // alone rather than deleted on startup — it is inert once nothing reads it,
  // and reaching into a user's browser storage to tidy up is a bigger action
  // than the tidiness is worth.
  const [filterUsername, setFilterUsername] = useState('');
  const [sortField, setSortField] = useState<SortField>(() => {
    const saved = localStorage.getItem('library-sort-field');
    return (saved as SortField) || 'name';
  });
  const [sortDirection, setSortDirection] = useState<SortDirection>(() => {
    const saved = localStorage.getItem('library-sort-direction');
    return (saved as SortDirection) || 'asc';
  });
  // Paging (task 2, 2026-08-29 server-driven-lists) — same PaginationBar the
  // Archives list uses. `-1` means "all" (PaginationBar's own convention).
  // The page the address names (WS-13 E13 C03), else the first.
  const [page, setPage] = useState(() => {
    const fromUrl = Number(searchParams.get('page'));
    return Number.isInteger(fromUrl) && fromUrl > 1 ? fromUrl : 1;
  });
  const [perPage, setPerPage] = useState(() => {
    const saved = localStorage.getItem('library-per-page');
    return saved ? Number(saved) : 50;
  });
  useEffect(() => {
    localStorage.setItem('library-per-page', String(perPage));
  }, [perPage]);

  // Update selectedFolderId when URL parameter changes (e.g., navigating from Project or Archive page)
  useEffect(() => {
    const folderParam = searchParams.get('folder');
    if (folderParam) {
      const newFolderId = parseInt(folderParam, 10);
      setSelectedFolderId(newFolderId);
    } else {
      // The address is the open folder: none there is the top level (the
      // browser's Back out of the first folder).
      setSelectedFolderId(null);
    }
  }, [searchParams]);

  // Queries
  const { data: settings } = useQuery({
    queryKey: ['ui-preferences'],
    queryFn: () => api.getUiPreferences() as Promise<AppSettings>,
  });
  const timeFormat: TimeFormat = settings?.time_format || 'system';
  const dateFormat: DateFormat = settings?.date_format || 'system';

  // Hand a library file to the operator's own desktop slicer. ⚠️ The token URL
  // first so the file is reachable with auth on; the plain download URL is the
  // fallback for an install with auth disabled, where minting one would 404.
  const preferredSlicer: SlicerType = settings?.open_in_slicer || settings?.preferred_slicer || 'bambu_studio';
  const handleOpenInSlicer = useCallback(
    async (file: LibraryFileListItem) => {
      try {
        const { token } = await api.createLibrarySlicerToken(file.id);
        const path = api.getLibrarySlicerDownloadUrl(file.id, token, file.filename, file.file_type);
        openInSlicer(`${window.location.origin}${path}`, preferredSlicer);
      } catch {
        const path = api.getLibraryFileDownloadUrl(file.id);
        openInSlicer(`${window.location.origin}${path}`, preferredSlicer);
      }
    },
    [preferredSlicer],
  );
  const { data: folders, isLoading: foldersLoading } = useQuery({
    queryKey: ['library-folders'],
    queryFn: () => api.getLibraryFolders(),
  });

  // Recursive folder tree sort (#1770). Applies the same comparator to the
  // top-level list AND to each level of `children`, so sort order is uniform
  // at every depth of nesting. When sorting by activity, folders with no file
  // activity (`latest_activity_at` is null) fall back to name and are pushed
  // to the end so an empty folder doesn't elbow a recently-used one.
  const sortedFolders = useMemo(() => {
    if (!folders) return folders;
    const sortLevel = (items: LibraryFolderTree[]): LibraryFolderTree[] => {
      const sorted = [...items].sort((a, b) => {
        let comparison = 0;
        if (folderSortField === 'name') {
          comparison = a.name.localeCompare(b.name);
        } else {
          const aTs = a.latest_activity_at ? new Date(a.latest_activity_at).getTime() : null;
          const bTs = b.latest_activity_at ? new Date(b.latest_activity_at).getTime() : null;
          if (aTs === null && bTs === null) {
            comparison = a.name.localeCompare(b.name);
          } else if (aTs === null) {
            return 1;
          } else if (bTs === null) {
            return -1;
          } else {
            comparison = aTs - bTs;
          }
        }
        return folderSortDirection === 'asc' ? comparison : -comparison;
      });
      return sorted.map((f) => ({ ...f, children: sortLevel(f.children) }));
    };
    return sortLevel(folders);
  }, [folders, folderSortField, folderSortDirection]);

  // #1621 promised "external folders are surfaced separately below" but the
  // tree rendered one interleaved alphabetical list, so a linked NAS root sat
  // in the middle of the user's own folders — and everything after the
  // "External" header read as its child. Split at ROOT level only: an
  // external living deeper in the tree belongs to its parent and stays put.
  const ownRootFolders = useMemo(() => sortedFolders?.filter((f) => !f.is_external), [sortedFolders]);
  const externalRootFolders = useMemo(() => sortedFolders?.filter((f) => f.is_external), [sortedFolders]);
  // The columns view's tree: own folders first, external mounts after — the sidebar's order.
  const columnFolders = useMemo(
    () => (ownRootFolders && externalRootFolders ? [...ownRootFolders, ...externalRootFolders] : undefined),
    [ownRootFolders, externalRootFolders],
  );

  // Trash count for the header badge (#1008). Empty/error treated as zero so a
  // broken trash endpoint doesn't break the File Manager.
  const { data: trashCount } = useQuery({
    queryKey: ['library-trash-count'],
    queryFn: async () => {
      try {
        const res = await api.listLibraryTrash(1, 0);
        return res.total;
      } catch {
        return 0;
      }
    },
    staleTime: 30_000,
  });

  // #1268 — user-tag catalog. Loaded once; drives the filter rail, the
  // per-file chip labels, and the two tag modals. `tagFilterKey` is the
  // sorted id list so the library-files query cache is stable regardless
  // of the order tags were toggled in.
  const tagFilterKey = useMemo(() => [...selectedTagIds].sort((a, b) => a - b), [selectedTagIds]);
  const { data: tagCatalog = [] } = useQuery({
    queryKey: libraryTagsQueryKey,
    queryFn: api.getLibraryTags,
  });
  // The catalog carries BOTH kinds since m128, and the filter row shows both.
  //
  // A system tag nobody's library uses is noise, so it is offered only when
  // something carries it. The count is GLOBAL, from the catalog — the row this
  // replaced derived it from the loaded page, so pills vanished as you
  // narrowed, which made switching from one to another impossible: the second
  // was already off the screen.
  const systemTagPills = useMemo(
    () => tagCatalog.filter((tag) => tag.is_system && tag.file_count > 0),
    [tagCatalog],
  );
  // User tags are offered always. Asymmetric on purpose: somebody created that
  // one deliberately, and an empty tag is precisely the one worth seeing.
  const userTagPills = useMemo(() => tagCatalog.filter((tag) => !tag.is_system), [tagCatalog]);
  const tagsById = useMemo(() => {
    const m = new Map<number, string>();
    for (const tag of tagCatalog) m.set(tag.id, tag.name);
    return m;
  }, [tagCatalog]);
  // Prune selected tag ids that no longer exist (a tag was deleted from the
  // catalog) so the filter never strands on a phantom id.
  useEffect(() => {
    if (tagCatalog.length === 0) return;
    setSelectedTagIds((prev) => {
      const next = prev.filter((id) => tagsById.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [tagCatalog.length, tagsById]);
  const toggleTagFilter = useCallback((tagId: number) => {
    setSelectedTagIds((prev) =>
      prev.includes(tagId) ? prev.filter((id) => id !== tagId) : [...prev, tagId],
    );
  }, []);

  // Is anything narrowing the library right now? Five independent filters, two
  // of which are easy to forget: the computed-tag chip row survives reloads in
  // localStorage, and the user-tag filter is applied SERVER-side, so it empties
  // the listing itself rather than the client-side view of it.
  const anyFilterActive =
    searchQuery.trim() !== '' ||
    filterType !== 'all' ||
    unprintedOnly ||
    filterUsername.trim() !== '' ||
    selectedTagIds.length > 0;
  const activeFilterCount = Number(filterType !== 'all') + Number(unprintedOnly)
    + Number(filterUsername.trim() !== '') + selectedTagIds.length;

  /**
   * One definition of what "clear filters" means, because the button used to
   * carry its own partial one inline — search and type only — and quietly left
   * three filters running. Four filters now rather than five: the computed-tag
   * predicate folded into `selectedTagIds` when both kinds of tag became rows
   * in one catalog.
   */
  const clearAllFilters = useCallback(() => {
    setSearchQuery('');
    setSearchCurrentFolder(false);
    setFilterType('all');
    setUnprintedOnly(false);
    setFilterUsername('');
    setSelectedTagIds([]);
  }, []);

  const allFilesRecursive = settings?.library_all_files_recursive ?? false;
  const hasSearchQuery = debouncedSearchQuery.trim().length > 0;
  // An explicit local search keeps the selected folder and expands its
  // subtree. Otherwise text search clears both folder and pseudo-root scopes,
  // so it covers every file, including external storage.
  const searchExpandsSubfolders = selectedFolderId !== null && hasSearchQuery && searchCurrentFolder;
  const searchIsGlobal = hasSearchQuery && !searchExpandsSubfolders;
  const effectiveFolderId = searchIsGlobal ? null : selectedFolderId;

  // Any filter/sort/scope change invalidates the current page — staying on
  // page 4 of a narrower result is a page nobody asked for. Resetting this in
  // a `useEffect` lands one render late: the query would fire once with
  // {newFilter, oldPage} on the render the filter itself changed, then a
  // SECOND time after the effect's `setPage(1)` commits. Adjusting `page`
  // right here during render (React's documented "you might not need an
  // effect" idiom) means the mismatched render is thrown away before it
  // commits — its `useQuery` never gets a chance to fetch — so the query
  // only ever sees the correct, already-reset combination.
  const pageResetSignature = JSON.stringify([
    selectedFolderId,
    topLevelView,
    tagFilterKey,
    debouncedSearchQuery,
    searchCurrentFolder,
    filterType,
    unprintedOnly,
    filterUsername,
    sortField,
    sortDirection,
  ]);
  const [prevPageResetSignature, setPrevPageResetSignature] = useState(pageResetSignature);
  let effectivePage = page;
  if (pageResetSignature !== prevPageResetSignature) {
    setPrevPageResetSignature(pageResetSignature);
    setPage(1);
    effectivePage = 1;
    // A filter change swaps out the rows under any selection made before it
    // — same reasoning as `onPageChange` below, just triggered by a filter
    // instead of the pager.
    setSelectedFiles([]);
  }

  // Server-driven (task 2, 2026-08-29 server-driven-lists) — every filter,
  // the sort and the page all become request params; task 1's envelope
  // ({items, meta}) replaces the flat array this used to fetch, so there is
  // no client-side filter/sort pass left to run over the result.
  const libraryFileParams: LibraryFileListParams = {
    folder_id: effectiveFolderId,
    // "All Files" (selectedFolderId === null): include_root=false lists every
    // file across all subfolders recursively (#1499), include_root=true
    // scopes to root-level files only. Gated on the library_all_files_recursive
    // setting (default off → root-only, the pre-#1499 behaviour). When a
    // specific folder is selected the backend ignores include_root.
    include_root: searchIsGlobal ? false : effectiveFolderId === null ? !allFilesRecursive : true,
    // At the top level, topLevelView scopes the result to internal managed
    // storage vs the union of every external folder (#1621); per-folder
    // selection passes no scope.
    scope: searchIsGlobal || effectiveFolderId !== null ? undefined : topLevelView,
    // #1268: a non-empty tag_ids makes the backend bypass folder/root scoping
    // entirely (tags are cross-cutting).
    tag_ids: tagFilterKey,
    recursive: searchExpandsSubfolders,
    folder_scope: searchExpandsSubfolders,
    q: debouncedSearchQuery.trim() || undefined,
    file_type: filterType !== 'all' ? filterType : undefined,
    unprinted_only: unprintedOnly,
    username: filterUsername || undefined,
    sort_by: `${sortField}_${sortDirection}`,
    page: effectivePage,
    per_page: perPage === -1 ? undefined : perPage,
    all: perPage === -1 ? true : undefined,
  };
  const { data: filesPage, isLoading: filesLoading } = useQuery({
    queryKey: ['library-files', libraryFileParams],
    queryFn: () => api.getLibraryFilesPaged(libraryFileParams),
    placeholderData: (prev) => prev,
    // The columns ask for their own levels; one flat page behind them would be a wasted request.
    enabled: !columnsView,
  });
  const files = columnsView ? columnFiles : filesPage?.items;
  const meta = columnsView ? undefined : filesPage?.meta;
  // The page's sort and filters as every column sends them — the same values
  // the list sends, minus the folder scope, which is the column's own.
  const columnFilters: ColumnFilters = useMemo(
    () => ({
      tag_ids: tagFilterKey,
      q: debouncedSearchQuery.trim() || undefined,
      file_type: filterType !== 'all' ? filterType : undefined,
      unprinted_only: unprintedOnly,
      username: filterUsername || undefined,
      sort_by: `${sortField}_${sortDirection}`,
    }),
    [tagFilterKey, debouncedSearchQuery, filterType, unprintedOnly, filterUsername, sortField, sortDirection],
  );

  // Out-of-range page clamp: the server, not a local guess, is what says
  // `page` no longer exists (the last item on it was deleted, or the
  // narrowing filter this page was fetched under no longer matches enough
  // rows) — that only becomes known once its response lands, unlike the
  // filter-driven reset above, which is decided from state that's already
  // available at render time. Left unclamped this renders "No files yet"
  // (an empty items array reads as an empty library, not a stale page) with
  // the pager itself showing `current_page > last_page`.
  useEffect(() => {
    if (meta && page > meta.last_page) {
      setPage(meta.last_page || 1);
      // Third page-mutation path, same reasoning as the other two: whatever
      // was ticked on the page that just stopped existing must not keep
      // handing the bulk bar (Move / Delete / Tag) an id for a row that is
      // no longer on screen.
      setSelectedFiles([]);
    }
  }, [meta, page]);

  const { data: stats } = useQuery({
    queryKey: ['library-stats'],
    queryFn: () => api.getLibraryStats(),
  });

  // Get users for the username filter autocomplete. The slim listing, not the
  // full one: only the name is rendered, and the full listing is admin-gated —
  // an operator who may filter by user but not administer them got an empty
  // datalist with no indication why.
  const { data: users } = useQuery({
    queryKey: ['users-slim'],
    queryFn: api.getUsersSlim,
  });

  // File types for the filter dropdown: the common list ∪ whatever
  // `file_type` values the CURRENT page's rows actually carry — file_type is
  // an OPEN set (see COMMON_LIBRARY_FILE_TYPES above), so a type outside the
  // common list must still be offered when this page contains one. Stable
  // order: common types first (their fixed, hand-picked order), then any
  // extra types alphabetically, deduplicated.
  const fileTypes = useMemo(() => {
    const common: readonly string[] = COMMON_LIBRARY_FILE_TYPES;
    const extras = Array.from(
      new Set((files ?? []).map((f) => f.file_type).filter((t) => !common.includes(t))),
    ).sort();
    return [...COMMON_LIBRARY_FILE_TYPES, ...extras];
  }, [files]);

  // Filtering, sorting and paging all happen server-side now (task 1 + this
  // task's params above) — this is a pass-through so every render call site
  // below keeps reading `filteredAndSortedFiles` unmodified.
  const filteredAndSortedFiles = useMemo(() => files ?? [], [files]);

  // Check if disk space is low
  const isDiskSpaceLow = useMemo(() => {
    if (!stats || !settings) return false;
    const thresholdBytes = (settings.library_disk_warning_gb || 5) * 1024 * 1024 * 1024;
    return stats.disk_free_bytes < thresholdBytes;
  }, [stats, settings]);

  // An external scan is a background job; these are its numbers as they land.
  const handleScanFinished = useCallback(
    (_folderId: number, state: LibraryScanState) => {
      if (state.status === 'failed') {
        showToast(t('fileManager.toast.scanFailed', { error: state.error || '' }), 'error');
        return;
      }
      if (state.skippedDeletions) {
        // Deliberately not a success toast. Nothing was deleted, and the reason
        // is one the operator has to act on — the strip keeps saying it.
        showToast(t('fileManager.toast.scanSkippedDeletions'), 'warning');
        return;
      }
      if (state.warnings) {
        showToast(t('fileManager.toast.scanWarnings', { count: state.warnings }), 'warning');
        return;
      }
      showToast(t('fileManager.toast.folderScanned', { added: state.added, removed: state.removed }), 'success');
    },
    [showToast, t]
  );
  const { scans, markStarted: markScanStarted, dismiss: dismissScan } = useLibraryScanProgress(handleScanFinished);
  const activeScan = selectedFolderId ? scans[selectedFolderId] : undefined;

  // Mutations
  const createFolderMutation = useMutation({
    mutationFn: (data: LibraryFolderCreate) => api.createLibraryFolder(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      setShowNewFolderModal(false);
      showToast(t('fileManager.toast.folderCreated'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const createExternalFolderMutation = useMutation({
    mutationFn: async (data: ExternalFolderCreate) => {
      const folder = await api.createExternalFolder(data);
      // Auto-scan after creation. Returns as soon as the job exists — a share
      // with thousands of files no longer holds this dialog open.
      const job = await api.scanExternalFolder(folder.id);
      return { folder, job };
    },
    onSuccess: ({ folder, job }) => {
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      setShowExternalFolderModal(false);
      selectFolder(folder.id);
      markScanStarted(folder.id, job.job_id);
      showToast(t('fileManager.toast.externalFolderLinked'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  // ⚠️ Starting a scan is all this does now. It used to wait for the counts,
  // which is why a NAS share could hold the request — and SQLite's write lock —
  // for minutes. The counts arrive on the socket; see useLibraryScanProgress.
  const scanExternalFolderMutation = useMutation({
    mutationFn: (folderId: number) => api.scanExternalFolder(folderId),
    onSuccess: (result, folderId) => {
      markScanStarted(folderId, result.job_id);
      showToast(t('fileManager.toast.scanStarted'), 'info');
    },
    onError: (error: Error) => {
      // A scan of this folder is already running — a fact, not a failure. The
      // usual way to see one is reloading the tab mid-walk, when the strip that
      // was following it is gone but the walk is not.
      const already = error instanceof ApiError && error.status === 409;
      showToast(already ? t('fileManager.toast.scanAlreadyRunning') : error.message, already ? 'info' : 'error');
    },
  });

  const deleteFolderMutation = useMutation({
    mutationFn: (id: number) => api.deleteLibraryFolder(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      // The folder's files go to the trash — its list and the header badge,
      // as for a file delete — and their plates leave their products.
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
      invalidateProductFiles(queryClient);
      if (selectedFolderId === deleteConfirm?.id) {
        selectFolder(null);
      }
      setDeleteConfirm(null);
      showToast(t('fileManager.toast.folderDeleted'), 'success');
    },
    onError: (error: Error) => {
      setDeleteConfirm(null);
      showToast(error.message, 'error');
    },
  });

  const deleteFileMutation = useMutation({
    mutationFn: (id: number) => api.deleteLibraryFile(id),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      // Soft-delete moves the row into the trash table — refresh both the
      // header badge counter and the trash list so navigating to the
      // trash page picks the new row up immediately. Without this the
      // global 60s staleTime on QueryClient (App.tsx) keeps the trash
      // queries on a stale snapshot that pre-dates this delete.
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
      // A trashed file's plates leave every product it belonged to (WS-13 E1 CL4).
      invalidateProductFiles(queryClient);
      setSelectedFiles((prev) => prev.filter((id) => id !== deleteConfirm?.id));
      setDeleteConfirm(null);
      showToast(t('fileManager.toast.fileDeleted'), 'success');
    },
    onError: (error: Error) => {
      setDeleteConfirm(null);
      showToast(error.message, 'error');
    },
  });

  const bulkDeleteMutation = useMutation({
    mutationFn: (fileIds: number[]) => api.bulkDeleteLibrary(fileIds, []),
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-stats'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash'] });
      queryClient.invalidateQueries({ queryKey: ['library-trash-count'] });
      invalidateProductFiles(queryClient);
      // What happened, not what was asked for. A file whose queue item is
      // mid-print is skipped by the backend, and counting the request reported
      // it as deleted.
      showToast(
        result.skipped_files
          ? t('fileManager.toast.filesDeletedWithSkipped', {
              count: result.deleted_files,
              skipped: result.skipped_files,
            })
          : t('fileManager.toast.filesDeleted', { count: result.deleted_files }),
        'success',
      );
      setSelectedFiles([]);
      setDeleteConfirm(null);
    },
    onError: (error: Error) => {
      setDeleteConfirm(null);
      showToast(error.message, 'error');
    },
  });

  const moveFilesMutation = useMutation({
    mutationFn: ({ fileIds, folderId }: { fileIds: number[]; folderId: number | null }) =>
      api.moveLibraryFiles(fileIds, folderId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      // A move into or out of a product's folder relinks the files (WS-13 E13): the catalog's
      // figures and what the products print from follow, as after a link from the dialog.
      invalidateProductCatalog(queryClient);
      invalidateProductFiles(queryClient);
      setSelectedFiles([]);
      setShowMoveModal(false);
      showToast(t('fileManager.toast.filesMoved'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const renameFileMutation = useMutation({
    mutationFn: ({ id, filename }: { id: number; filename: string }) =>
      api.updateLibraryFile(id, { filename }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      setRenameItem(null);
      showToast(t('fileManager.toast.fileRenamed'), 'success');
    },
    onError: (error: Error) => {
      setRenameItem(null);
      showToast(error.message, 'error');
    },
  });

  const renameFolderMutation = useMutation({
    mutationFn: ({ id, name }: { id: number; name: string }) =>
      api.updateLibraryFolder(id, { name }),
    onSuccess: () => {
      // Invalidate both folders and files - files may display folder info
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      setRenameItem(null);
      showToast(t('fileManager.toast.folderRenamed'), 'success');
    },
    onError: (error: Error) => {
      setRenameItem(null);
      showToast(error.message, 'error');
    },
  });

  // A folder under another parent (`null` = the library root; the API's word for
  // the root is 0, since a missing `parent_id` means "leave it where it is").
  // Selection is by id, so an open folder stays open wherever it lands; the
  // dialog and a drop both show a refusal themselves, by its code.
  const moveFolderMutation = useMutation({
    mutationFn: ({ id, parentId }: { id: number; parentId: number | null }) =>
      api.updateLibraryFolder(id, { parent_id: parentId ?? 0 }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      showToast(t('fileManager.moveFolder.moved'), 'success');
    },
  });

  // Shared with everyone, or private again (N56).
  const shareFolderMutation = useMutation({
    mutationFn: ({ id, shared }: { id: number; shared: boolean }) => api.updateLibraryFolder(id, { shared }),
    onSuccess: (_, variables) => {
      queryClient.invalidateQueries({ queryKey: ['library-folders'] });
      showToast(t(variables.shared ? 'fileManager.toast.folderShared' : 'fileManager.toast.folderUnshared'), 'success');
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const toggleFolderShared = (folder: LibraryFolderTree) =>
    shareFolderMutation.mutate({ id: folder.id, shared: !folder.shared });

  // The page's one owner of STEP thumbnail jobs: it polls only active receipts and reports through the ordinary
  // library invalidation, so every other view learns from the same refetch. What one poll ended is told once per
  // kind (a batch, a restart that drops every job), never one identical toast per file.
  const stepJobCallbacks = useMemo(
    () => ({
      // A file whose job ended — or whose job the server no longer has, which may have finished meanwhile — shows
      // its picture afresh; the list itself is read once per poll, in onSettled.
      onSucceeded: (fileId: number) => setThumbnailVersions((prev) => ({ ...prev, [fileId]: Date.now() })),
      onFailed: () => {},
      onExpired: (fileId: number) => setThumbnailVersions((prev) => ({ ...prev, [fileId]: Date.now() })),
      onSettled: ({ succeeded, failed, expired }: StepJobSummary) => {
        if (succeeded.length + expired.length > 0) queryClient.invalidateQueries({ queryKey: ['library-files'] });
        if (succeeded.length === 1) showToast(t('fileManager.stepThumbnail.ready'), 'success');
        else if (succeeded.length > 1) showToast(t('fileManager.stepThumbnail.readyMany', { count: succeeded.length }), 'success');
        for (const [code, count] of countByReason(failed.map((item) => item.code))) {
          const reason = t(thumbnailReasonKey(code));
          showToast(
            count === 1
              ? t('fileManager.stepThumbnail.failed', { reason })
              : t('fileManager.stepThumbnail.failedMany', { count, reason }),
            'error',
          );
        }
        if (expired.length === 1) showToast(t('fileManager.stepThumbnail.expired'), 'info');
        else if (expired.length > 1) showToast(t('fileManager.stepThumbnail.expiredMany', { count: expired.length }), 'info');
      },
    }),
    [queryClient, showToast, t],
  );
  const stepJobs = useStepThumbnailJobs(stepJobCallbacks);
  // The next keyset page of STEP files missing a picture; continuing is the operator's explicit press.
  const [stepCursor, setStepCursor] = useState(0);

  const batchThumbnailMutation = useMutation({
    mutationFn: async () => {
      const legacy = await api.batchGenerateStlThumbnails({ all_missing: true });
      const step = hasPermission('library:update_all')
        ? await api.createThumbnailJobs({ all_missing: true, after_id: stepCursor }).then(
            (answer) => ({ answer, refusal: null as string | null }),
            // the STEP half refused (jobs not running, a rights change): said, never swallowed
            (error: unknown) => ({ answer: null, refusal: stepRefusalCode(error) }),
          )
        : null;
      return { legacy, step: step?.answer ?? null, stepRefusal: step?.refusal ?? null, stepAsked: step !== null };
    },
    onSuccess: ({ legacy: result, step, stepRefusal, stepAsked }) => {
      if (stepRefusal) {
        showToast(t('fileManager.stepThumbnail.notQueued', { reason: t(thumbnailReasonKey(stepRefusal)) }), 'error');
      }
      const queued = step?.results.filter((item) => item.receipt_id) ?? [];
      const refused = step?.results.filter((item) => !item.receipt_id && item.error_code) ?? [];
      if (step) {
        if (queued.length > 0) {
          stepJobs.track(step.jobs_epoch, queued);
          showToast(t('fileManager.stepThumbnail.queuedMany', { count: queued.length }), 'info');
        }
        for (const [code, count] of countByReason(refused.map((item) => item.error_code))) {
          const reason = t(thumbnailReasonKey(code));
          showToast(
            count === 1
              ? t('fileManager.stepThumbnail.notQueued', { reason })
              : t('fileManager.stepThumbnail.notQueuedMany', { count, reason }),
            'error',
          );
        }
        // A file the full queue turned away is asked again by the next press, not skipped by the cursor.
        const turnedAway = refused.filter((item) => item.error_code === 'queue_full').map((item) => item.file_id);
        const cursor = turnedAway.length > 0 ? Math.min(...turnedAway) - 1 : (step.next_after_id ?? 0);
        setStepCursor(cursor);
        if (cursor) showToast(t('fileManager.stepThumbnail.moreRemain'), 'info');
      }
      const stepAnswered = stepRefusal !== null || queued.length + refused.length > 0;
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      // Update thumbnail versions for cache busting
      if (result.succeeded > 0) {
        const now = Date.now();
        const newVersions: Record<number, number> = {};
        result.results.forEach((r) => {
          if (r.success) {
            newVersions[r.file_id] = now;
          }
        });
        setThumbnailVersions((prev) => ({ ...prev, ...newVersions }));
      }
      if (result.succeeded > 0 && result.failed === 0) {
        showToast(t('fileManager.toast.thumbnailsGenerated', { count: result.succeeded }), 'success');
      } else if (result.succeeded > 0 && result.failed > 0) {
        showToast(t('fileManager.toast.thumbnailsGeneratedPartial', { succeeded: result.succeeded, failed: result.failed }), 'success');
      } else if (result.processed === 0) {
        // STEP files were not asked about for someone who may not make their pictures: say so only of STL and OBJ.
        if (!stepAsked) showToast(t('fileManager.toast.noStlObjMissingThumbnails'), 'info');
        else if (!stepAnswered) showToast(t('fileManager.toast.noStlMissingThumbnails'), 'info');
      } else {
        const first = result.results[0];
        const error = first?.error_code ? t(thumbnailReasonKey(first.error_code)) : first?.error || t('common.unknownError');
        showToast(t('fileManager.toast.failedToGenerateThumbnails', { error }), 'error');
      }
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  const singleThumbnailMutation = useMutation({
    mutationFn: (fileId: number) => api.batchGenerateStlThumbnails({ file_ids: [fileId] }),
    // Track which file is mid-regen so the cards can show an overlay
    // spinner. ``mutation.variables`` IS the file id while pending, but
    // mirroring it into a state keeps the prop-drilling shape simple
    // (one number/null instead of poking at the mutation object).
    onSuccess: (result) => {
      queryClient.invalidateQueries({ queryKey: ['library-files'] });
      // Update thumbnail version for cache busting
      if (result.succeeded > 0) {
        const fileId = result.results[0]?.file_id;
        if (fileId) {
          setThumbnailVersions((prev) => ({ ...prev, [fileId]: Date.now() }));
        }
        showToast(t('fileManager.toast.thumbnailGenerated'), 'success');
      } else {
        showToast(t('fileManager.toast.failedToGenerateThumbnail', { error: result.results[0]?.error || t('common.unknownError') }), 'error');
      }
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });

  // A STEP picture is made in the background: the button queues a job and the polling owner reports its end.
  const stepThumbnailMutation = useMutation({
    mutationFn: (fileId: number) => api.createThumbnailJobs({ file_ids: [fileId] }),
    onSuccess: (response) => {
      const item = response.results[0];
      if (item?.receipt_id) {
        stepJobs.track(response.jobs_epoch, response.results);
        showToast(t('fileManager.stepThumbnail.queued'), 'info');
      } else {
        showToast(t('fileManager.stepThumbnail.notQueued', { reason: t(thumbnailReasonKey(item?.error_code)) }), 'error');
      }
    },
    onError: (error: Error) => showToast(error.message, 'error'),
  });
  const handleGenerateThumbnail = (file: LibraryFileListItem) =>
    isCadThumbnailType(file.file_type) ? stepThumbnailMutation.mutate(file.id) : singleThumbnailMutation.mutate(file.id);
  const handleCancelThumbnail = async (file: LibraryFileListItem) => {
    const code = await stepJobs.cancel(file.id);
    // The job had ended, or the server no longer has it: the hook already told which, as a poll would.
    if (code === 'finished' || code === 'job_expired') return;
    if (code) showToast(t('fileManager.stepThumbnail.cancelFailed', { reason: t(thumbnailReasonKey(code)) }), 'error');
    else showToast(t('fileManager.stepThumbnail.canceled'), 'info');
  };
  const isThumbnailBusy = (fileId: number) =>
    regeneratingFileId === fileId ||
    stepJobs.activeFileIds.has(fileId) ||
    (stepThumbnailMutation.isPending && stepThumbnailMutation.variables === fileId);

  // Derive the in-flight file id from the mutation directly. While
  // pending, ``variables`` is the file id passed to ``mutate(id)``;
  // when settled it falls back to null and the overlay clears.
  const regeneratingFileId = singleThumbnailMutation.isPending
    ? (singleThumbnailMutation.variables ?? null)
    : null;

  // Get sliced files from selection — predicate now reads from
  // ``file_tags`` via the shared ``isPrintable`` helper instead of a
  // local filename-suffix scan, so bulk-print actions agree with the
  // per-row Print button on what counts as "printable".
  const selectedSlicedFiles = useMemo(() => {
    if (!files) return [];
    return files.filter((f) => selectedFiles.includes(f.id) && isPrintable(f));
  }, [files, selectedFiles]);

  // Files the library wizard can turn into an order — any selected .3mf
  // container, sliced or not (`parts-preview` reads plate metadata off
  // whichever ones already have it).
  const selectedPlannable = useMemo(
    () => (files ?? []).filter((f) => selectedFiles.includes(f.id) && is3mf(f)),
    [files, selectedFiles],
  );

  // "Assemble project" lays out raw models: every selected file, in the order shown. One file that is not
  // a model it can read (STL / OBJ, or STEP converted on the server) disables the button, with the reason in its title.
  const selectedForAssembly = useMemo(
    () => (files ?? []).filter((f) => selectedFiles.includes(f.id)),
    [files, selectedFiles],
  );
  const notAssemblable = selectedForAssembly.filter((file) => !canAssembleFile(file));
  const assemblyBlocked = notAssemblable.length > 0;

  // Schedule one file from its own ⋮ menu — a run over one file, which leaves
  // the selection alone like Move and Tags do from there. Single-plate it looks
  // exactly as the dialog always did; multi-plate it opens with every plate
  // ticked and queues one item per plate (see `queueSequence` above).
  const scheduleOne = useCallback(
    (file: LibraryFileListItem) => setQueueSequence({ files: [file], fromSelection: false }),
    [],
  );

  // Handlers
  const handleFileSelect = useCallback((id: number) => {
    // Always toggle selection (multi-select by default)
    setSelectedFiles((prev) => {
      return prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id];
    });
  }, []);

  // Open the archive page filtered to this file's print history. The file
  // name rides along so the archive page can show a "prints of <name>" chip
  // without a second lookup.
  // "Open" — what a double click (or Enter) does: the viewer the file's own
  // menu offers for its type.
  const openPreview = useCallback((file: LibraryFileListItem) => {
    const kind = previewKindOf(file);
    if (kind === 'image') setImageFile(file);
    else if (kind === 'model') setViewerFile(file);
    else if (kind === 'pdf') setPdfFile(file);
  }, []);

  const handleOpenArchives = useCallback((file: LibraryFileListItem) => {
    const params = new URLSearchParams({
      file: String(file.id),
      fileName: file.print_name || file.filename,
    });
    navigate(`/archives?${params.toString()}`);
  }, [navigate]);

  const handleSelectAll = useCallback(() => {
    if (filteredAndSortedFiles.length > 0) {
      setSelectedFiles(filteredAndSortedFiles.map((f) => f.id));
    }
  }, [filteredAndSortedFiles]);

  const handleDeselectAll = useCallback(() => {
    setSelectedFiles([]);
  }, []);

  const handleUploadComplete = () => {
    queryClient.invalidateQueries({ queryKey: ['library-files'] });
    queryClient.invalidateQueries({ queryKey: ['library-folders'] });
    queryClient.invalidateQueries({ queryKey: ['library-stats'] });
  };

  // Page-level drag-drop: drop anywhere over the files area opens
  // FileUploadModal with the files preloaded. dragenter/dragleave fire for
  // every child element, so the counter avoids the overlay flickering as the
  // pointer moves between nested nodes.
  // ⚠️ Only a drag of files from the operating system: a folder or a file of
  // the library dragged onto a folder carries types of its own (and, when the
  // pointer grabbed a thumbnail, the browser's `Files` beside them).
  // Find the selected folder in the tree to check external status
  const selectedFolder = useMemo(() => {
    if (!selectedFolderId || !folders) return null;
    const findFolder = (items: LibraryFolderTree[]): LibraryFolderTree | null => {
      for (const item of items) {
        if (item.id === selectedFolderId) return item;
        const found = findFolder(item.children);
        if (found) return found;
      }
      return null;
    };
    return findFolder(folders);
  }, [selectedFolderId, folders]);

  // N56: a user adds files and folders only to their own folders, shared ones and the
  // root; a folder they only pass through on the way to a file of theirs is view-only.
  const canWriteHere = selectedFolder ? canWriteInto(selectedFolder) : true;
  const canUploadHere = hasPermission('library:upload') && canWriteHere;
  const notWritableTitle = hasPermission('library:upload') && !canWriteHere ? t('fileManager.folderNotWritable') : undefined;

  const handlePageDragEnter = (e: DragEvent<HTMLDivElement>) => {
    if (!canUploadHere) return;
    if (!isOsFileDrag(e.dataTransfer.types)) return;
    e.preventDefault();
    dragCounterRef.current += 1;
    setIsPageDragging(true);
  };
  const handlePageDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!canUploadHere) return;
    if (!isOsFileDrag(e.dataTransfer.types)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  };
  const handlePageDragLeave = (e: DragEvent<HTMLDivElement>) => {
    if (!canUploadHere) return;
    e.preventDefault();
    dragCounterRef.current = Math.max(0, dragCounterRef.current - 1);
    if (dragCounterRef.current === 0) setIsPageDragging(false);
  };
  const handlePageDrop = (e: DragEvent<HTMLDivElement>) => {
    if (!canUploadHere) return;
    if (e.dataTransfer.types.includes('Files') && !isOsFileDrag(e.dataTransfer.types)) return;
    e.preventDefault();
    dragCounterRef.current = 0;
    setIsPageDragging(false);
    const files = Array.from(e.dataTransfer.files);
    if (files.length === 0) return;
    setDroppedFiles(files);
    setShowUploadModal(true);
  };

  // Harden the drag overlay against the cancel paths the counter alone misses:
  // Escape mid-drag, or a drop/dragend that lands outside the drop area (drag
  // back out of the window, release off-page). Without these the overlay stays
  // stuck until a refresh (upstream Bambuddy #1510). Listeners only live while
  // the overlay is showing, so they never interfere with normal interaction.
  useEffect(() => {
    if (!isPageDragging) return;
    const reset = () => {
      dragCounterRef.current = 0;
      setIsPageDragging(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') reset();
    };
    document.addEventListener('drop', reset);
    document.addEventListener('dragend', reset);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('drop', reset);
      document.removeEventListener('dragend', reset);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [isPageDragging]);

  const handleDownload = (id: number) => {
    api.downloadLibraryFile(id).catch((err) => {
      console.error('Library file download failed:', err);
    });
  };

  const handleDeleteConfirm = () => {
    if (!deleteConfirm) return;
    if (deleteConfirm.type === 'file') {
      deleteFileMutation.mutate(deleteConfirm.id);
    } else if (deleteConfirm.type === 'folder') {
      deleteFolderMutation.mutate(deleteConfirm.id);
    } else if (deleteConfirm.type === 'bulk') {
      bulkDeleteMutation.mutate(selectedFiles);
    }
  };

  const isDeleting = deleteFolderMutation.isPending || deleteFileMutation.isPending || bulkDeleteMutation.isPending;

  const isLoading = foldersLoading || filesLoading;

  // The "External" root is a virtual node whose children are linked shares —
  // "New folder" has nothing meaningful to create there (it used to silently
  // create at the library root), so the button disables and points at Link.
  const atExternalRoot = selectedFolderId === null && topLevelView === 'external';

  // Drag-and-drop onto a folder: the same two moves the dialogs make, through
  // the same mutations — the server's checks are untouched.
  const dnd = useLibraryDragDrop({
    folders,
    canMoveFolder: (folder) => canMoveFolders(hasPermission) && canMoveFolder(folder, hasPermission),
    canDragFile: (file) => canModify('library', 'update', file.created_by_id),
    canChangeProducts: hasPermission('products:update'),
    filesDraggedWith: (file) =>
      selectedFiles.includes(file.id) ? (files ?? []).filter((f) => selectedFiles.includes(f.id)) : [file],
    onMoveFolder: (folder, parentId) => {
      moveFolderMutation
        .mutateAsync({ id: folder.id, parentId })
        .catch((error: unknown) => showToast(folderMoveRefusalText(t, error), 'error'));
    },
    onMoveFiles: (moved, folderId) => moveFilesMutation.mutate({ fileIds: moved.map((f) => f.id), folderId }),
    onHoverExpand: (folderId) => setFolderExpanded(folderId, true),
  });

  // One renderer for both root groups of the sidebar tree (own folders under
  // "All files", external roots under the "External" header) so the split
  // can't let their props drift apart.
  const renderRootFolder = (folder: LibraryFolderTree) => (
    <FolderTreeItem
      key={`${folder.id}-${expandFoldersByDefault ? 'e' : 'c'}`}
      folder={folder}
      depth={1}
      selectedFolderId={selectedFolderId}
      onSelect={selectFolder}
      onDelete={(id) => setDeleteConfirm({ type: 'folder', id })}
      onLink={setLinkFolder}
      onRename={(f) => setRenameItem({ type: 'folder', id: f.id, name: f.name })}
      onMove={setMoveFolderTarget}
      onToggleShared={toggleFolderShared}
      expandedOverrides={expandedOverrides}
      onExpandedChange={setFolderExpanded}
      dnd={dnd}
      wrapNames={wrapFolderNames}
      defaultExpanded={expandFoldersByDefault}
      hasPermission={hasPermission}
      t={t}
      timeFormat={timeFormat}
      dateFormat={dateFormat}
    />
  );

  const cardPopupFile = cardPopupId != null ? (filteredAndSortedFiles.find((f) => f.id === cardPopupId) ?? null) : null;

  // The card, wired exactly once: the grid maps over this, and the list's popup
  // renders it for one file - so the popup can never drift from the grid.
  // «Add to order…» (WS-13 E13 C03): the manager's place — folder, page, selection — goes
  // into the address before the dialog opens, because the dialog leaves for the order
  // the batch went to and Back from there must land here again.
  const openAddToOrder = (file: LibraryFileListItem, plateIndex: number | null = null) => {
    const place = new URLSearchParams();
    if (selectedFolderId != null) place.set('folder', String(selectedFolderId));
    place.set('page', String(page));
    if (selectedFiles.length > 0) place.set('selected', selectedFiles.join(','));
    setSearchParams(place, { replace: true });
    setAddToOrderTarget({ file, plateIndex });
  };

  const assembleOne = (file: LibraryFileListItem) => setAssembleMode({ kind: 'new', files: [file] });

  const renderFileCard = (file: LibraryFileListItem) => (
    <FileCard
      key={file.id}
      file={file}
      isSelected={selectedFiles.includes(file.id)}
      t={t}
      onSelect={handleFileSelect}
      onOpenArchives={handleOpenArchives}
      onDelete={(id) => setDeleteConfirm({ type: 'file', id })}
      onDownload={handleDownload}
      onAddToQueue={(id) => {
        const target = files?.find((f) => f.id === id);
        if (target) scheduleOne(target);
      }}
      onPrint={setPrintFile}
      onSlice={setSliceFile}
      onAssemble={assembleOne}
      onRelayout={(f) => setAssembleMode({ kind: 'relayout', fileId: f.id, filename: f.filename })}
      onOpenInSlicer={handleOpenInSlicer}
      useSlicerApi={settings?.use_slicer_api ?? false}
      desktopSlicer={preferredSlicer}
      onPreview3d={setViewerFile}
      onOpen={openPreview}
      onViewImage={setImageFile}
      onViewPdf={setPdfFile}
      onDetails={setDetailsFile}
      onNewVersion={setNewVersionFile}
      onVersionLag={setMigrationFile}
      onModelCard={setModelCardFile}
      onRename={(f) => setRenameItem({ type: 'file', id: f.id, name: f.filename })}
      onSwapDeclaration={setSwapDeclarationFile}
      onLink={setLinkFile}
      onGenerateThumbnail={handleGenerateThumbnail}
      onCancelThumbnail={handleCancelThumbnail}
      thumbnailJobActive={stepJobs.activeFileIds.has(file.id)}
      onPlateGallery={(f, plateIndex) => setGalleryTarget({ file: f, plateIndex })}
      onAddToOrder={openAddToOrder}
      onMove={setMoveFile}
      dragProps={dnd.fileDragProps(file)}
      onTags={(f, anchor) => setTagsPopover({ file: f, anchor })}
      onTagClick={toggleTagFilter}
      thumbnailVersion={thumbnailVersions[file.id]}
      isRegeneratingThumbnail={isThumbnailBusy(file.id)}
      hasPermission={hasPermission}
      canModify={canModify}
      authEnabled={authEnabled}
      timeFormat={timeFormat}
      dateFormat={dateFormat}
    />
  );

  return (
    // The window minus the compact header (`--app-top`, 56 px below 1144 px): a bare
    // 100vh made the document taller than the window between 1024 and 1143 px.
    <div className="p-4 min-h-[calc(100vh-var(--app-top,0px))] lg:h-[calc(100vh-var(--app-top,0px))] flex flex-col">
      {/* Header */}
      <div ref={libraryToolbarRef} className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 mb-4">
        <div className="flex items-center gap-3">
          <div>
            <h1 className="text-2xl font-bold text-white flex items-center gap-3"><FolderOpen className="w-6 h-6 text-bambu-green" />{t('fileManager.title')}</h1>
            <p className="hidden sm:block text-sm text-bambu-gray">{t('fileManager.subtitle')}</p>
          </div>
        </div>
        <div className="flex items-center gap-2 sm:gap-3 flex-wrap sm:flex-1 sm:justify-end min-w-0">
          <ListViewToggle value={viewMode} onChange={changeViewMode} options={[
            { value: 'grid', icon: LayoutGrid, label: t('list.view.cards') },
            { value: 'list', icon: List, label: t('list.view.list') },
            { value: 'columns', icon: Columns3, label: t('list.view.columns') },
          ]} />

          <div className="hidden sm:contents">
          <div className="w-px h-6 bg-bambu-dark-tertiary" />

          <Button
            variant="outline"
            size="sm"
            onClick={() => batchThumbnailMutation.mutate()}
            disabled={batchThumbnailMutation.isPending || !hasAnyPermission('library:update_own', 'library:update_all')}
            data-hint={!hasAnyPermission('library:update_own', 'library:update_all') ? t('fileManager.noPermissionGenerateThumbnail') : t('fileManager.generateThumbnailsForMissing')}
          >
            {batchThumbnailMutation.isPending ? (
              <Loader2 className="w-4 h-4 mr-2 animate-spin" />
            ) : (
              <Image className="w-4 h-4 mr-2" />
            )}
            {t('fileManager.generateThumbnails')}
          </Button>
          <Button
            variant="outline"
            size="sm"
            data-library-action="external"
            onClick={() => setShowExternalFolderModal(true)}
            disabled={!hasPermission('settings:update')}
            data-hint={!hasPermission('settings:update') ? t('fileManager.noPermissionLinkExternal') : t('fileManager.linkExternalFolder')}
          >
            <FolderSymlink className="w-4 h-4 mr-2" />
            {t('fileManager.linkExternal')}
          </Button>
          <Button
            variant="outline"
            size="sm"
            data-library-action="new-folder"
            onClick={() => setShowNewFolderModal(true)}
            disabled={!canUploadHere || atExternalRoot}
            data-hint={
              !hasPermission('library:upload')
                ? t('fileManager.noPermissionCreateFolder')
                : atExternalRoot
                  ? t('fileManager.newFolderExternalRootHint')
                  : notWritableTitle
            }
          >
            <FolderPlus className="w-4 h-4 mr-2" />
            {t('fileManager.newFolder')}
          </Button>
          <Button
            variant="outline"
            size="sm"
            data-library-action="tags"
            onClick={() => setShowTagsModal(true)}
            data-hint={t('fileManager.tags.manageTitle')}
          >
            <TagIcon className="w-4 h-4 mr-2" />
            {t('fileManager.tags.manage')}
          </Button>
          </div>
          <Button
            variant="primary"
            size="sm"
            onClick={() => setShowUploadModal(true)}
            disabled={!canUploadHere}
            data-hint={!hasPermission('library:upload') ? t('fileManager.noPermissionUpload') : notWritableTitle}
          >
            <Upload className="w-4 h-4 mr-2" />
            {t('common.upload')}
          </Button>
          <div className="sm:hidden">
            <CardActionMenu
              key={mobileMenuEpoch}
              testId="library-mobile-actions"
              label={t('fileManager.mobileActions')}
              width="max-content"
              estimatedHeight={360}
              triggerClassName="min-h-11 min-w-11 flex items-center justify-center rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-secondary text-bambu-gray hover:text-white focus-visible:ring-2 focus-visible:ring-bambu-green"
            >
              {(close) => <>
                {[
                  { label: t('fileManager.generateThumbnails'), icon: Image, disabled: batchThumbnailMutation.isPending || !hasAnyPermission('library:update_own', 'library:update_all'), title: !hasAnyPermission('library:update_own', 'library:update_all') ? t('fileManager.noPermissionGenerateThumbnail') : t('fileManager.generateThumbnailsForMissing'), action: () => batchThumbnailMutation.mutate() },
                  { label: t('fileManager.linkExternal'), icon: FolderSymlink, disabled: !hasPermission('settings:update'), title: !hasPermission('settings:update') ? t('fileManager.noPermissionLinkExternal') : t('fileManager.linkExternalFolder'), dialog: 'external', action: () => setShowExternalFolderModal(true) },
                  { label: t('fileManager.newFolder'), icon: FolderPlus, disabled: !canUploadHere || atExternalRoot, title: !hasPermission('library:upload') ? t('fileManager.noPermissionCreateFolder') : atExternalRoot ? t('fileManager.newFolderExternalRootHint') : notWritableTitle, dialog: 'new-folder', action: () => setShowNewFolderModal(true) },
                  { label: t('fileManager.tags.manage'), icon: TagIcon, title: t('fileManager.tags.manageTitle'), dialog: 'tags', action: () => setShowTagsModal(true) },
                  ...(filteredAndSortedFiles.length > 0 ? [{ label: t('fileManager.selectAll'), icon: CheckSquare, action: handleSelectAll }] : []),
                  ...(hasAnyPermission('library:delete_own', 'library:delete_all') ? [{ label: t('libraryTrash.headerButton'), icon: Trash2, title: t('libraryTrash.headerTooltip'), count: trashCount, action: () => navigate('/files/trash') }] : []),
                  ...(hasPermission('library:purge') ? [{ label: t('libraryPurge.headerButton'), icon: Trash2, title: t('libraryPurge.headerTooltip'), dialog: 'purge', action: () => setShowPurgeModal(true) }] : []),
                ].map((item) => {
                  const { label, icon: Icon, action } = item;
                  return <CardActionMenuItem key={label} disabled={'disabled' in item && item.disabled}
                    title={'title' in item ? item.title : undefined} className="min-h-11"
                    onSelect={() => {
                      toolbarDialogOrigin.current = ('dialog' in item ? item.dialog : null) ?? null;
                      close(); action();
                    }}>
                    <Icon className="h-4 w-4 shrink-0" /><span>{label}</span>
                    {'count' in item && !!item.count && <span className="ml-auto text-xs text-bambu-gray">{item.count}</span>}
                  </CardActionMenuItem>;
                })}
              </>}
            </CardActionMenu>
          </div>
          <div data-library-action="purge" className="hidden sm:contents">
          {hasAnyPermission('library:delete_own', 'library:delete_all') && (
            <TrashSplitButton
              trashHref="/files/trash"
              trashLabel={t('libraryTrash.headerButton')}
              trashTooltip={t('libraryTrash.headerTooltip')}
              count={trashCount}
              onPurgeClick={hasPermission('library:purge') ? () => setShowPurgeModal(true) : undefined}
              purgeLabel={t('libraryPurge.headerButton')}
              purgeTooltip={t('libraryPurge.headerTooltip')}
            />
          )}
          </div>
        </div>
      </div>

      {/* Disk space warning */}
      {isDiskSpaceLow && stats && settings && (
        <div className="flex items-center gap-3 mb-4 p-3 bg-amber-500/10 border border-amber-500/30 rounded-lg">
          <AlertTriangle className="w-5 h-5 text-amber-500 flex-shrink-0" />
          <div className="flex-1">
            <p className="text-sm text-amber-500 font-medium">{t('fileManager.lowDiskSpaceWarning')}</p>
            <p className="text-xs text-amber-500/80">
              {t('fileManager.lowDiskSpaceDetails', { free: formatFileSize(stats.disk_free_bytes), total: formatFileSize(stats.disk_total_bytes), threshold: settings.library_disk_warning_gb })}
            </p>
          </div>
        </div>
      )}

      {/* Stats bar */}
      {stats && (
        <div className="flex flex-wrap items-center gap-3 sm:gap-4 mb-4 px-3 py-2 sm:py-3 bg-bambu-dark-secondary rounded-lg border border-bambu-dark-tertiary">
          <div className="flex items-center gap-2 text-sm">
            <File className="w-4 h-4 text-bambu-green" />
            <span className="text-bambu-gray">{t('fileManager.files')}:</span>
            <span className="text-white font-medium">{stats.total_files}</span>
          </div>
          <div className="hidden sm:flex items-center gap-2 text-sm">
            <FolderOpen className="w-4 h-4 text-blue-600 dark:text-blue-400" />
            <span className="text-bambu-gray">{t('fileManager.folders')}:</span>
            <span className="text-white font-medium">{stats.total_folders}</span>
          </div>
          <div className="hidden sm:flex items-center gap-2 text-sm">
            <HardDrive className="w-4 h-4 text-amber-600 dark:text-amber-400" />
            <span className="text-bambu-gray">{t('fileManager.size')}:</span>
            <span className="text-white font-medium">{formatFileSize(stats.total_size_bytes)}</span>
          </div>
          <div className="flex items-center gap-2 text-sm ml-auto">
            <span className="text-bambu-gray">{t('fileManager.free')}:</span>
            <span className={`font-medium ${isDiskSpaceLow ? 'text-amber-500' : 'text-white'}`}>
              {formatFileSize(stats.disk_free_bytes)}
            </span>
          </div>
        </div>
      )}

      {/* Main content */}
      <div className="flex-1 flex flex-col lg:flex-row gap-4 min-h-0">
        {/* Mobile folder selector */}
        <div className="lg:hidden">
          <Select
            tone="raised"
            className="w-full"
            value={selectedFolderId !== null ? String(selectedFolderId) : `__top:${topLevelView}`}
            onChange={(e) => {
              const v = e.target.value;
              if (v.startsWith('__top:')) {
                selectFolder(null);
                setTopLevelView(v.slice('__top:'.length) as 'internal' | 'external');
              } else {
                selectFolder(parseInt(v, 10));
              }
            }}
          >
            {/* Same grouping as the desktop sidebar: own folders under
                "All files", external roots after the "External" entry. */}
            <option value="__top:internal">📁 {t('fileManager.allFiles')}</option>
            {(() => {
              // Flatten folder tree for mobile selector
              const flattenFolders = (items: LibraryFolderTree[], depth = 0): { id: number; name: string; fileCount: number; depth: number }[] => {
                const result: { id: number; name: string; fileCount: number; depth: number }[] = [];
                for (const item of items) {
                  result.push({ id: item.id, name: item.name, fileCount: item.file_count, depth });
                  if (item.children.length > 0) {
                    result.push(...flattenFolders(item.children, depth + 1));
                  }
                }
                return result;
              };
              const toOptions = (items: LibraryFolderTree[] | undefined) =>
                flattenFolders(items ?? [], 1).map((folder) => (
                  <option key={folder.id} value={folder.id}>
                    {'│ '.repeat(folder.depth)}📂 {folder.name} {folder.fileCount > 0 ? `(${folder.fileCount})` : ''}
                  </option>
                ));
              return (
                <>
                  {toOptions(ownRootFolders)}
                  {folders?.some((f) => f.is_external) && (
                    <option value="__top:external">🔗 {t('fileManager.allExternal')}</option>
                  )}
                  {toOptions(externalRootFolders)}
                </>
              );
            })()}
          </Select>
        </div>

        {/* Folder sidebar - resizable, hidden on mobile */}
        <div
          ref={sidebarRef}
          className="hidden lg:flex flex-shrink-0 bg-bambu-dark-secondary rounded-lg border border-bambu-dark-tertiary overflow-hidden flex-col relative lg:sticky lg:top-[calc(var(--app-top)+1rem)] lg:self-start lg:min-h-[calc(100vh-14rem)] lg:max-h-[calc(100vh-6rem)]"
          style={{ width: `${sidebarWidth}px` }}
        >
          {/* Resize handle - drag to resize, double-click to reset */}
          <div
            className={`absolute right-0 top-0 bottom-0 w-1.5 cursor-col-resize z-10 group/resize flex items-center justify-center transition-colors ${
              isResizing ? 'bg-bambu-green' : 'hover:bg-bambu-green/50'
            }`}
            onMouseDown={(e) => {
              e.preventDefault();
              setIsResizing(true);
            }}
            onDoubleClick={() => {
              setSidebarWidth(256); // Reset to default w-64
              localStorage.setItem('library-sidebar-width', '256');
            }}
            data-hint={t('fileManager.dragToResizeTooltip')}
          >
            {/* Grip dots */}
            <div className={`flex flex-col gap-1 opacity-0 group-hover/resize:opacity-100 transition-opacity ${isResizing ? 'opacity-100' : ''}`}>
              <div className="w-0.5 h-0.5 rounded-full bg-white/70" />
              <div className="w-0.5 h-0.5 rounded-full bg-white/70" />
              <div className="w-0.5 h-0.5 rounded-full bg-white/70" />
            </div>
          </div>
          <div className="p-3 border-b border-bambu-dark-tertiary flex items-center justify-between gap-2">
            <h2 className="text-sm font-medium text-white shrink-0">{t('fileManager.folders')}</h2>
            <div className="flex items-center gap-1.5 min-w-0">
              {/* Folder tree sort (#1770). Dropdown drives the comparator;
                  direction button flips asc/desc. Both persist to localStorage
                  on change so the choice survives reloads. */}
              <Select
                size="xs"
                tone="muted"
                className="min-w-0"
                value={folderSortField}
                onChange={(e) => {
                  const v = e.target.value === 'activity' ? 'activity' : 'name';
                  setFolderSortField(v);
                  localStorage.setItem('library-folder-sort-field', v);
                }}
                data-hint={t('fileManager.folderSort')}
                aria-label={t('fileManager.folderSort')}
              >
                <option value="name">{t('fileManager.folderSortByName')}</option>
                <option value="activity">{t('fileManager.folderSortByActivity')}</option>
              </Select>
              {/* One control, not three loose buttons: they all answer "how
                  does this panel look", and at the sidebar's 200px floor the
                  air between them is width the folder names want. Each is as
                  tall as the select beside it — a 28px button next to a 24px
                  `xs` field never lined up. */}
              <div className="shrink-0 flex items-center">
                <button
                  onClick={() => {
                    const newValue = folderSortDirection === 'asc' ? 'desc' : 'asc';
                    setFolderSortDirection(newValue);
                    localStorage.setItem('library-folder-sort-direction', newValue);
                  }}
                  className="p-1 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark transition-colors"
                  data-hint={folderSortDirection === 'asc' ? t('fileManager.ascending') : t('fileManager.descending')}
                  aria-label={folderSortDirection === 'asc' ? t('fileManager.ascending') : t('fileManager.descending')}
                >
                  {folderSortDirection === 'asc' ? (
                    <ArrowUpNarrowWide className="w-4 h-4" />
                  ) : (
                    <ArrowDownWideNarrow className="w-4 h-4" />
                  )}
                </button>
                <button
                  onClick={() => {
                    const newValue = !expandFoldersByDefault;
                    setExpandFoldersByDefault(newValue);
                    // The switch is "all open" / "all closed": hand-made changes go with it.
                    setExpandedOverrides({});
                    localStorage.setItem('library-collapse-folders', String(!newValue));
                  }}
                  className={`p-1 rounded transition-colors ${
                    expandFoldersByDefault
                      ? 'bg-bambu-green/20 text-bambu-green'
                      : 'text-bambu-gray hover:text-white hover:bg-bambu-dark'
                  }`}
                  data-hint={expandFoldersByDefault ? t('fileManager.collapseFoldersByDefault') : t('fileManager.expandFoldersByDefault')}
                  aria-label={expandFoldersByDefault ? t('fileManager.collapseFoldersByDefault') : t('fileManager.expandFoldersByDefault')}
                >
                  <ListCollapse className="w-4 h-4" />
                </button>
                <button
                  onClick={() => {
                    const newValue = !wrapFolderNames;
                    setWrapFolderNames(newValue);
                    localStorage.setItem('library-wrap-folders', String(newValue));
                  }}
                  className={`p-1 rounded transition-colors ${
                    wrapFolderNames
                      ? 'bg-bambu-green/20 text-bambu-green'
                      : 'text-bambu-gray hover:text-white hover:bg-bambu-dark'
                  }`}
                  data-hint={wrapFolderNames ? t('fileManager.disableTextWrapping') : t('fileManager.enableTextWrapping')}
                  aria-label={wrapFolderNames ? t('fileManager.disableTextWrapping') : t('fileManager.enableTextWrapping')}
                >
                  <WrapText className="w-4 h-4" />
                </button>
              </div>
            </div>
          </div>
          <div className="flex-1 overflow-y-auto p-2">
            {/* "Internal" root = the user's own uploaded / managed-storage
                files only; its folders render indented beneath it. External
                roots live under the "External" header below, so a linked NAS
                can't drown the user's own uploads (#1621). */}
            <div
              data-folder-root
              // "All Files" is the library root: a folder or files dropped here go there.
              {...dnd.dropProps(null)}
              className={`flex items-center gap-2 px-2 py-1.5 rounded cursor-pointer transition-colors ${
                selectedFolderId === null && topLevelView === 'internal'
                  ? 'bg-bambu-green/20 text-bambu-green'
                  : 'hover:bg-bambu-dark text-white'
              } ${DROP_STATE_CLASS[dnd.dropState(null) ?? 'none']}`}
              onClick={() => {
                selectFolder(null);
                setTopLevelView('internal');
              }}
            >
              <FileBox className="w-4 h-4" />
              <span className="text-sm">{t('fileManager.allFiles')}</span>
            </div>

            {/* Folder tree — re-key on the collapse toggle so flipping it
                remounts every FolderTreeItem, which re-reads defaultExpanded
                and makes the preference take effect immediately. Own folders
                render here, under "All files"; external roots render below,
                under the "External" header — each header heads its group. */}
            {ownRootFolders?.map(renderRootFolder)}

            {/* External (combined) — only shown when at least one external
                folder is linked. Single-folder users don't need a combined
                view; clicking the individual folder is just as fast. */}
            {folders?.some((f) => f.is_external) && (
              <div
                className={`flex items-center gap-2 px-2 py-1.5 rounded cursor-pointer transition-colors ${
                  selectedFolderId === null && topLevelView === 'external'
                    ? 'bg-bambu-green/20 text-bambu-green'
                    : 'hover:bg-bambu-dark text-white'
                }`}
                onClick={() => {
                  selectFolder(null);
                  setTopLevelView('external');
                }}
              >
                <FolderSymlink className="w-4 h-4 text-purple-600 dark:text-purple-400" />
                <span className="text-sm">{t('fileManager.allExternal')}</span>
              </div>
            )}
            {externalRootFolders?.map(renderRootFolder)}
          </div>
        </div>

        {/* Files area */}
        <div
          className="flex-1 flex flex-col min-w-0 min-h-0 relative"
          onDragEnter={handlePageDragEnter}
          onDragOver={handlePageDragOver}
          onDragLeave={handlePageDragLeave}
          onDrop={handlePageDrop}
        >
          {isPageDragging && (
            <div className="absolute inset-0 z-30 pointer-events-none flex items-center justify-center rounded-lg border-2 border-dashed border-bambu-green bg-bambu-green/10 backdrop-blur-sm">
              <div className="flex flex-col items-center gap-3 text-center px-4">
                <Upload className="w-12 h-12 text-bambu-green" />
                <p className="text-lg font-medium text-white">{t('fileManager.dropFilesToUpload')}</p>
                <p className="text-sm text-bambu-green">{t('fileManager.dropFilesToUploadHint')}</p>
              </div>
            </div>
          )}
          {/* External folder info bar */}
          {selectedFolder?.is_external && (
            <div className="flex items-center gap-3 mb-4 p-3 bg-purple-50 dark:bg-purple-500/10 border border-purple-300 dark:border-purple-500/30 rounded-lg">
              <FolderSymlink className="w-5 h-5 text-purple-600 dark:text-purple-400 flex-shrink-0" />
              <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2">
                  <span className="text-sm font-medium text-purple-700 dark:text-purple-300">{t('fileManager.externalFolder')}</span>
                  {selectedFolder.external_readonly && (
                    <span className="text-xs px-1.5 py-0.5 rounded bg-amber-100 dark:bg-amber-500/20 text-amber-700 dark:text-amber-400 flex items-center gap-1">
                      <Lock className="w-3 h-3" />
                      {t('fileManager.readOnly')}
                    </span>
                  )}
                </div>
                <p className="text-xs text-bambu-gray truncate font-mono" data-hint={selectedFolder.external_path || ''}>
                  {selectedFolder.external_path}
                </p>
              </div>
              <Button
                variant="secondary"
                size="sm"
                onClick={() => selectedFolderId && scanExternalFolderMutation.mutate(selectedFolderId)}
                disabled={scanExternalFolderMutation.isPending || activeScan?.status === 'running'}
                data-hint={t('fileManager.scanFolder')}
              >
                {scanExternalFolderMutation.isPending || activeScan?.status === 'running' ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <RefreshCw className="w-4 h-4" />
                )}
                <span className="ml-1.5">{t('fileManager.scanFolder')}</span>
              </Button>
            </div>
          )}
          {/* Scan progress. The walk runs in the background now, so this strip
              is the only place its numbers appear — and the only place an
              unreachable mount is explained. */}
          {activeScan && activeScan.status === 'running' && (
            <div className="mb-4 p-3 bg-bambu-dark-secondary border border-bambu-dark-tertiary rounded-lg">
              <div className="flex items-center gap-3">
                <Loader2 className="w-4 h-4 text-bambu-green animate-spin flex-shrink-0" />
                <span className="text-sm text-white">
                  {activeScan.total > 0
                    ? t('fileManager.scanProgress.counted', { seen: activeScan.seen, total: activeScan.total })
                    : t('fileManager.scanProgress.counting')}
                </span>
                <span className="text-xs text-bambu-gray ml-auto tabular-nums">
                  {t('fileManager.scanProgress.counters', {
                    added: activeScan.added,
                    updated: activeScan.updated,
                    removed: activeScan.removed,
                  })}
                </span>
              </div>
              {activeScan.total > 0 && (
                <div className="mt-2 h-1 bg-bambu-dark rounded-full overflow-hidden">
                  <div
                    className="h-full bg-bambu-green transition-all duration-300"
                    style={{ width: `${Math.min(100, Math.round((activeScan.seen / activeScan.total) * 100))}%` }}
                  />
                </div>
              )}
            </div>
          )}
          {activeScan && activeScan.status === 'failed' && (
            <div className="flex items-start gap-3 mb-4 p-3 bg-red-500/10 border border-red-500/30 rounded-lg">
              <AlertTriangle className="w-5 h-5 text-red-400 flex-shrink-0 mt-0.5" />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-red-300">{t('fileManager.scanProgress.failed')}</p>
                {activeScan.error && (
                  <p className="text-xs text-bambu-gray mt-0.5 break-words">{activeScan.error}</p>
                )}
              </div>
              <button
                onClick={() => selectedFolderId && dismissScan(selectedFolderId)}
                className="text-bambu-gray hover:text-white flex-shrink-0"
                aria-label={t('common.dismiss')} data-hint={t('common.dismiss')}
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}
          {activeScan && activeScan.status === 'finished' && activeScan.skippedDeletions && (
            <div className="flex items-start gap-3 mb-4 p-3 bg-amber-500/10 border border-amber-500/30 rounded-lg">
              <AlertTriangle className="w-5 h-5 text-amber-400 flex-shrink-0 mt-0.5" />
              <div className="flex-1 min-w-0">
                <p className="text-sm font-medium text-amber-300">
                  {t('fileManager.scanProgress.skippedDeletionsTitle')}
                </p>
                <p className="text-xs text-bambu-gray mt-0.5">
                  {t('fileManager.scanProgress.skippedDeletionsBody')}
                </p>
              </div>
              <button
                onClick={() => selectedFolderId && dismissScan(selectedFolderId)}
                className="text-bambu-gray hover:text-white flex-shrink-0"
                aria-label={t('common.dismiss')} data-hint={t('common.dismiss')}
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}
          {/* Combined toolbar: search/filters/sort (row 1) + selection actions (row 2).
              ⚠️ `files` is now the server-FILTERED page, not the raw
              folder/tag-scoped fetch — a filter that matches zero rows would
              otherwise hide this toolbar exactly when it's needed to clear or
              adjust the filter, so `anyFilterActive` keeps it up regardless. */}
          {files && (files.length > 0 || anyFilterActive || columnsView) && (
            <div className="flex flex-col gap-2 mb-4 p-3 bg-bambu-dark-secondary rounded-lg border border-bambu-dark-tertiary sm:sticky sm:top-(--app-top) z-10 lg:static">
            <div className="flex sm:hidden items-center gap-2 flex-wrap">
              <Button variant="secondary" size="sm" aria-expanded={mobileSearchOpen}
                aria-controls={mobileSearchId} onClick={() => setMobileSearchOpen((open) => !open)}>
                <Search className="w-4 h-4" />{t('fileManager.mobileSearch')}
              </Button>
              <Button variant="secondary" size="sm" aria-expanded={mobileFiltersOpen}
                aria-controls={`${mobileFiltersId}${systemTagPills.length > 0 || userTagPills.length > 0 ? ` ${mobileTagsId}` : ''}`} onClick={() => setMobileFiltersOpen((open) => !open)}>
                <SlidersHorizontal className="w-4 h-4" />{t('fileManager.mobileFilters')}
                {activeFilterCount > 0 && <span className="rounded-full bg-bambu-green px-1.5 text-white">{activeFilterCount}</span>}
              </Button>
              {anyFilterActive && files.length > 0 && <button type="button" className="min-h-11 px-2 text-sm text-bambu-gray hover:text-white"
                onClick={clearAllFilters}>{t('fileManager.clearFilters')}</button>}
            </div>
            {searchQuery.trim() && !mobileSearchOpen && (
              <button type="button" className="sm:hidden flex min-w-0 min-h-11 items-center gap-2 text-sm text-bambu-green text-left"
                onClick={() => setMobileSearchOpen(true)} aria-label={t('fileManager.mobileActiveSearch', { query: searchQuery })}>
                <Search className="w-4 h-4 shrink-0" /><span className="truncate">{searchQuery}</span>
              </button>
            )}
            <div className="flex flex-wrap items-stretch gap-2">
              <div id={mobileSearchId} className={`${mobileSearchOpen ? 'contents' : 'hidden'} sm:contents`}>
              {/* Search */}
              <div className="relative w-full sm:w-[28rem] h-9">
                <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray/50" />
                <input
                  ref={searchInputRef}
                  type="text"
                  placeholder={t('fileManager.searchFiles')}
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className={`w-full h-9 pl-10 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-sm text-white placeholder:text-bambu-gray/50 focus:outline-none focus:border-bambu-green ${searchQuery ? 'pr-9' : 'pr-3'}`}
                />
                {searchQuery && (
                  <button
                    type="button"
                    onClick={() => {
                      setSearchQuery('');
                      setSearchCurrentFolder(false);
                    }}
                    className="absolute right-2 top-1/2 -translate-y-1/2 p-0.5 rounded text-bambu-gray hover:text-white"
                    data-hint={t('common.clear')}
                    aria-label={t('common.clear')}
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>

              {selectedFolderId !== null && searchQuery.trim() && (
                <button
                  type="button"
                  onClick={() => setSearchCurrentFolder((scoped) => !scoped)}
                  aria-pressed={searchCurrentFolder}
                  // A column is one folder: its search never reaches below it.
                  disabled={columnsView}
                  data-hint={columnsView ? t('fileManager.columns.noSubfolderSearch') : undefined}
                  className={`h-9 px-3 text-sm rounded-lg border transition-colors disabled:opacity-50 disabled:cursor-not-allowed ${
                    searchCurrentFolder
                      ? 'bg-bambu-green/20 border-bambu-green text-bambu-green'
                      : 'bg-bambu-dark border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                  }`}
                >
                  {t('fileManager.searchCurrentFolder')}
                </button>
              )}
              </div>

              <div id={mobileFiltersId} className={`${mobileFiltersOpen ? 'contents' : 'hidden'} sm:contents`}>
              {/* Type filter */}
              <Select
                value={filterType}
                aria-label={t('common.type')} data-hint={t('common.type')}
                onChange={(e) => setFilterType(e.target.value)}
                className="min-w-[9rem]"
              >
                <option value="all">{t('fileManager.allTypes')}</option>
                {fileTypes.map((type) => (
                  <option key={type} value={type}>
                    {type.toUpperCase()}
                  </option>
                ))}
              </Select>

              {/* A toggle, not a fourth select: the question is binary, and a
                  two-option dropdown is heavier than its answer. */}
              <button
                type="button"
                onClick={() => setUnprintedOnly((on) => !on)}
                aria-pressed={unprintedOnly} data-hint={t('common.filterHint.unprinted')}
                className={`h-9 px-3 text-sm rounded-lg border transition-colors ${
                  unprintedOnly
                    ? 'bg-bambu-green/20 border-bambu-green text-bambu-green'
                    : 'bg-bambu-dark border-bambu-dark-tertiary text-bambu-gray hover:text-white'
                }`}
              >
                {t('fileManager.unprintedOnly')}
              </button>

              {/* Who uploaded it — only when auth is enabled, since without it
                  every file belongs to the same nobody. A list rather than the
                  text box with a datalist it used to be: the answer is always
                  one of a known set of people, and a box that accepts anything
                  invites a typo that silently returns nothing. */}
              {authEnabled && (
                <Select
                  className="w-40"
                  value={filterUsername}
                  onChange={(e) => setFilterUsername(e.target.value)}
                  aria-label={t('fileManager.filterByUser')} data-hint={t('fileManager.filterByUser')}
                >
                  <option value="">{t('fileManager.allUsers')}</option>
                  {users?.map((user) => (
                    <option key={user.id} value={user.username}>{user.username}</option>
                  ))}
                </Select>
              )}

              {/* Results count — `total` is now the server's grand total across
                  every page (`meta.total`), not the size of one client-side
                  fetch; `showing` is this page's own item count. */}
              {anyFilterActive && !columnsView && (
                <span className="h-9 flex items-center text-sm text-bambu-gray hidden sm:inline-flex">
                  {t('fileManager.resultsCount', { showing: filteredAndSortedFiles.length, total: meta?.total ?? 0 })}
                </span>
              )}

              {/* Sort - pushed to far right via ml-auto */}
              <div className="flex items-center gap-1 ml-auto">
                <Select aria-label={t('common.filterHint.sortBy')} data-hint={t('common.filterHint.sortBy')}
                  value={sortField}
                  onChange={(e) => {
                    const newField = e.target.value as SortField;
                    setSortField(newField);
                    localStorage.setItem('library-sort-field', newField);
                  }}
                  className="min-w-[9rem]"
                >
                  <option value="name">{t('common.name')}</option>
                  <option value="date">{t('common.date')}</option>
                  <option value="size">{t('fileManager.size')}</option>
                  <option value="type">{t('common.type')}</option>
                </Select>
                <button
                  onClick={() => setSortDirection((d) => {
                    const newDir = d === 'asc' ? 'desc' : 'asc';
                    localStorage.setItem('library-sort-direction', newDir);
                    return newDir;
                  })}
                  className="h-9 w-9 flex items-center justify-center bg-bambu-dark border border-bambu-dark-tertiary rounded-lg hover:border-bambu-green transition-colors"
                  aria-label={sortDirection === 'asc' ? t('fileManager.ascending') : t('fileManager.descending')} data-hint={sortDirection === 'asc' ? t('fileManager.ascending') : t('fileManager.descending')}
                >
                  {sortDirection === 'asc' ? (
                    <ArrowUpNarrowWide className="w-4 h-4 text-bambu-gray" />
                  ) : (
                    <ArrowDownWideNarrow className="w-4 h-4 text-bambu-gray" />
                  )}
                </button>
              </div>
              </div>
            </div>

            {/* #1268: recursive-search hint — placed below the toolbar row
                (not floating under the input) so it never overlaps wrapped
                filters on narrow breakpoints. */}
            {searchExpandsSubfolders && !columnsView && (
              <span className="text-[10px] text-bambu-gray whitespace-nowrap">
                {t('fileManager.searchSubfoldersHint')}
              </span>
            )}

            {/* THE tag filter row — both kinds, one mechanism. System pills
                first in their own colours, then a divider, then the user's own
                in green. Every one of them toggles the same `selectedTagIds`,
                which the server AND-filters through `tag_ids`; there is no
                client-side tag predicate any more. Active = filled with an X. */}
            {(systemTagPills.length > 0 || userTagPills.length > 0) && (
              // A row OF the filter panel, like the chip row it replaces —
              // same top border as the selection row below it. A tag filter
              // floating under the panel is a filter outside the filters.
              <div id={mobileTagsId} className={`${mobileFiltersOpen ? 'flex' : 'hidden'} sm:flex items-center gap-1.5 flex-wrap pt-2 border-t border-bambu-dark-tertiary max-sm:max-h-48 max-sm:overflow-y-auto`}>
                <span className="text-xs text-bambu-gray mr-1 inline-flex items-center gap-1">
                  <TagIcon className="w-3.5 h-3.5" />
                  {t('fileManager.tags.filterLabel')}
                </span>
                {systemTagPills.map((tag) => {
                  const active = selectedTagIds.includes(tag.id);
                  const style = tag.code ? getTagStyle(tag.code) : null;
                  // Second argument matters: a code this frontend has no
                  // translation for falls back to the backend's English name
                  // instead of rendering the key at the user.
                  const label = tag.code ? t(`library.tags.${tag.code}`, tag.name) : tag.name;
                  return (
                    <button
                      key={tag.id}
                      type="button"
                      onClick={() => toggleTagFilter(tag.id)}
                      className={`text-xs px-2 py-0.5 rounded font-medium transition-colors inline-flex items-center gap-1 ${
                        active
                          ? `${style?.bg ?? 'bg-bambu-gray/70'} ${style?.text ?? 'text-white'}`
                          : 'bg-bambu-dark border border-bambu-dark-tertiary text-bambu-gray hover:text-white hover:border-bambu-gray'
                      }`}
                    >
                      {label}
                      {active && <X className="w-3 h-3" />}
                    </button>
                  );
                })}
                {systemTagPills.length > 0 && userTagPills.length > 0 && (
                  // The two groups answer differently shaped questions — what a
                  // file IS versus what somebody called it — and without a break
                  // they read as one undifferentiated wall.
                  <span aria-hidden className="text-bambu-gray/30 px-1 select-none">
                    |
                  </span>
                )}
                {/* The user's own tags: clamped to two rows, searchable from a
                    dozen up — the catalogue grows without limit, the closed
                    system vocabulary before it does not. */}
                {userTagPills.length > 0 && (
                  <LibraryUserTagPills tags={userTagPills} selectedIds={selectedTagIds} onToggle={toggleTagFilter} />
                )}
                {selectedTagIds.length > 0 && (
                  <button
                    type="button"
                    onClick={() => setSelectedTagIds([])}
                    className="text-xs px-2 py-0.5 rounded text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary transition-colors"
                  >
                    {t('fileManager.tags.clearAll')}
                  </button>
                )}
              </div>
            )}

            {/* Selection row - rendered inside the same panel as a second row. */}
            {filteredAndSortedFiles.length > 0 && (
              <div className={`${selectedFiles.length > 0 ? 'flex' : 'hidden'} sm:flex flex-wrap items-center gap-2 pt-2 border-t border-bambu-dark-tertiary`}>
              {/* Select all / Deselect all */}
              {selectedFiles.length === filteredAndSortedFiles.length && selectedFiles.length > 0 ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleDeselectAll}
                >
                  <Square className="w-4 h-4 sm:mr-1" />
                  <span className="sr-only sm:not-sr-only">{t('fileManager.deselectAll')}</span>
                </Button>
              ) : (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={handleSelectAll}
                >
                  <CheckSquare className="w-4 h-4 sm:mr-1" />
                  <span className="sr-only sm:not-sr-only">{t('fileManager.selectAll')}</span>
                </Button>
              )}

              {selectedFiles.length > 0 && (
                <>
                  <span className="text-sm text-bambu-gray ml-2">
                    {t('fileManager.selected', { count: selectedFiles.length })}
                  </span>
                  <div className="hidden sm:block flex-1" />
                  <div className="w-full sm:w-auto flex flex-wrap items-center gap-2 mt-2 sm:mt-0">
                    {selectedSlicedFiles.length === 1 && (
                      <Button
                        variant="primary"
                        size="sm"
                        onClick={() => setPrintMultiFile(selectedSlicedFiles[0])}
                        disabled={!hasPermission('printers:control')}
                        data-hint={!hasPermission('printers:control') ? t('fileManager.noPermissionPrint') : undefined}
                      >
                        <Play className="w-4 h-4 sm:mr-1" />
                        <span className="sr-only sm:not-sr-only">{t('common.print')}</span>
                      </Button>
                    )}
                    {/* Gated on > 0, unlike Print above: the Schedule dialog
                        takes one group, so several files are the same dialog
                        once per group (QueueSequencer). Hidden rather than
                        disabled when nothing selected is sliced — a button that
                        opens a window saying "nothing here can be queued"
                        spends two clicks on what its absence says for free. */}
                    {selectedSlicedFiles.length > 0 && (
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setQueueSequence({ files: selectedSlicedFiles, fromSelection: true })}
                        disabled={!hasPermission('queue:create')}
                        data-hint={!hasPermission('queue:create') ? t('fileManager.noPermissionAddToQueue') : undefined}
                      >
                        <Clock className="w-4 h-4 sm:mr-1" />
                        <span className="sr-only sm:not-sr-only">{t('fileManager.schedulePrint')}</span>
                      </Button>
                    )}
                    {selectedPlannable.length > 0 && hasPermission('orders:create') && (
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setPlanFiles(selectedPlannable.map((f) => f.id))}
                      >
                        <ClipboardList className="w-4 h-4 sm:mr-1" />
                        <span className="sr-only sm:not-sr-only">{t('fileManager.computeOrder')}</span>
                      </Button>
                    )}
                    {selectedForAssembly.length > 0 && hasPermission('library:upload') && (
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => setAssembleMode({ kind: 'new', files: selectedForAssembly })}
                        disabled={assemblyBlocked}
                        data-hint={
                          assemblyBlocked
                            ? `${t('fileManager.assemble.onlyMeshes')}: ${notAssemblable.map((f) => f.filename).join(', ')}`
                            : t('fileManager.assemble.hint')
                        }
                      >
                        <LayoutGrid className="w-4 h-4 sm:mr-1" />
                        <span className="sr-only sm:not-sr-only">{t('fileManager.assemble.action')}</span>
                      </Button>
                    )}
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setShowMoveModal(true)}
                      disabled={!hasAnyPermission('library:update_own', 'library:update_all')}
                      data-hint={!hasAnyPermission('library:update_own', 'library:update_all') ? t('fileManager.noPermissionMoveFiles') : undefined}
                    >
                      <MoveRight className="w-4 h-4 sm:mr-1" />
                      <span className="sr-only sm:not-sr-only">{t('common.move')}</span>
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => setShowBulkTagsModal(true)}
                      disabled={!hasAnyPermission('library:update_own', 'library:update_all')}
                      data-hint={!hasAnyPermission('library:update_own', 'library:update_all') ? t('fileManager.tags.noPermission') : t('fileManager.tags.bulkTooltip')}
                    >
                      <TagIcon className="w-4 h-4 sm:mr-1" />
                      <span className="sr-only sm:not-sr-only">{t('fileManager.tags.tagAction')}</span>
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={() => {
                        if (selectedFiles.length === 1) {
                          setDeleteConfirm({ type: 'file', id: selectedFiles[0] });
                        } else {
                          setDeleteConfirm({ type: 'bulk', id: 0, count: selectedFiles.length });
                        }
                      }}
                      disabled={!hasAnyPermission('library:delete_own', 'library:delete_all')}
                      data-hint={!hasAnyPermission('library:delete_own', 'library:delete_all') ? t('fileManager.noPermissionDeleteFiles') : undefined}
                    >
                      <Trash2 className="w-4 h-4 sm:mr-1" />
                      <span className="sr-only sm:not-sr-only">{t('common.delete')}</span>
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={handleDeselectAll}
                    >
                      <X className="w-4 h-4 sm:mr-1" />
                      <span className="sr-only sm:not-sr-only">{t('common.clear')}</span>
                    </Button>
                  </div>
                </>
              )}
              </div>
            )}
            </div>
          )}

          {/* File grid/list */}
          {columnsView ? (
            <LibraryColumnsView
              folders={columnFolders}
              selectedFolderId={selectedFolderId}
              onSelectFolder={selectFolder}
              filters={columnFilters}
              filtersActive={anyFilterActive}
              selectedFiles={selectedFiles}
              onToggleFile={handleFileSelect}
              onOpenFile={openPreview}
              onDetails={setDetailsFile}
              onMoveFolder={setMoveFolderTarget}
              canMoveFolders={canMoveFolders(hasPermission)}
              onVisibleFilesChange={setColumnFiles}
              renderPreview={renderFileCard}
              thumbnailVersions={thumbnailVersions}
              dnd={dnd}
            />
          ) : isLoading ? (
            <div className="flex-1 flex items-center justify-center">
              <div className="flex flex-col items-center gap-3">
                <Loader2 className="w-8 h-8 animate-spin text-bambu-green" />
                <p className="text-sm text-bambu-gray">{t('fileManager.loadingFiles')}</p>
              </div>
            </div>
          ) : /* An EMPTY LISTING is not the same as an empty library. The
                 user-tag filter is applied server-side, so a filter that
                 matches nothing comes back as zero rows — and this branch used
                 to answer that with "No files yet" and an Upload button, which
                 is both wrong and a dead end: the reset lives in the branch
                 below, so the only way out was to know about the tag pill. */
          files?.length === 0 && !anyFilterActive ? (
            <div className="flex-1 flex flex-col items-center justify-center">
              <div className="p-4 bg-bambu-dark rounded-2xl mb-4">
                <FileBox className="w-12 h-12 text-bambu-gray/50" />
              </div>
              <h3 className="text-lg font-medium text-white mb-2">
                {selectedFolderId !== null
                  ? t('fileManager.folderIsEmpty')
                  : topLevelView === 'external'
                    ? t('fileManager.externalIsEmpty')
                    : t('fileManager.noFilesYet')}
              </h3>
              <p className="text-bambu-gray text-center max-w-md mb-4">
                {selectedFolderId !== null
                  ? t('fileManager.folderEmptyDescription')
                  : topLevelView === 'external'
                    ? t('fileManager.externalEmptyDescription')
                    : t('fileManager.noFilesDescription')}
              </p>
              <Button
                onClick={() => setShowUploadModal(true)}
                disabled={!canUploadHere}
                data-hint={!hasPermission('library:upload') ? t('fileManager.noPermissionUpload') : notWritableTitle}
              >
                <Plus className="w-4 h-4 mr-2" />
                {t('fileManager.uploadFiles')}
              </Button>
            </div>
          ) : filteredAndSortedFiles.length === 0 ? (
            <div className="flex-1 flex flex-col items-center justify-center">
              <div className="p-4 bg-bambu-dark rounded-2xl mb-4">
                <Search className="w-12 h-12 text-bambu-gray/50" />
              </div>
              <h3 className="text-lg font-medium text-white mb-2">{t('fileManager.noMatchingFiles')}</h3>
              <p className="text-bambu-gray text-center max-w-md mb-4">
                {t('fileManager.noMatchingFilesDescription')}
              </p>
              <Button variant="secondary" onClick={clearAllFilters}>
                {t('fileManager.clearFilters')}
              </Button>
            </div>
          ) : viewMode === 'grid' ? (
            <div className="@container flex-1 min-w-0 lg:overflow-y-auto">
              {/* Size columns by the actual file pane, including the folder tree's footprint.
                  Each card gets at least 15rem where space permits; wide layouts retain six columns. */}
              <div className="grid grid-cols-1 @min-[31rem]:grid-cols-2 @min-[47rem]:grid-cols-3 @min-[63rem]:grid-cols-4 @min-[79rem]:grid-cols-5 @min-[95rem]:grid-cols-6 gap-4">
                {filteredAndSortedFiles.map(renderFileCard)}
              </div>
            </div>
          ) : (
            <div className="flex-1 min-w-0 overflow-x-auto lg:overflow-y-auto">
              {/* Outer grid carries the column-template; header + every row
                  use ``grid-cols-subgrid`` so they share track widths. The
                  Actions column is therefore sized to the WIDEST row's
                  buttons (e.g. a sliced .gcode.3mf with all of: project,
                  notes, print, schedule, plate gallery, 3D, menu) — all
                  other rows then use that same width and align cleanly.
                  ⚠️ The name has a FLOOR and the tags a CEILING: a subgrid
                  track is as wide as its widest row, so one file with six
                  tags in an unbounded track squeezed every row's name to
                  nothing. Past the floors the list scrolls sideways in its
                  own box (`min-w-min` keeps the rows' ground under them). */}
              <div
                className={`grid min-w-min ${
                  authEnabled
                    ? 'grid-cols-[auto_minmax(16rem,1fr)_max-content_fit-content(14rem)_max-content_max-content_max-content]'
                    : 'grid-cols-[auto_minmax(16rem,1fr)_fit-content(14rem)_max-content_max-content_max-content]'
                } bg-bambu-dark-secondary rounded-lg border border-bambu-dark-tertiary`}
              >
                {/* List header - hidden on mobile, show simplified on small screens */}
                <div className="hidden sm:grid grid-cols-subgrid col-span-full gap-4 px-4 py-2 bg-bambu-dark-secondary border-b border-bambu-dark-tertiary text-xs text-bambu-gray font-medium">
                  <div className="w-6" />
                  <div className="text-center">{t('common.name')}</div>
                  {authEnabled && <div className="text-center">{t('fileManager.uploadedBy', { defaultValue: 'Uploaded By' })}</div>}
                  <div className="text-center">{t('common.type')}</div>
                  <div className="text-center">{t('fileManager.size')}</div>
                  <div className="text-center">{t('common.date')}</div>
                  <div className="text-center">{t('archives.list.actions')}</div>
                </div>
                {/* List rows */}
                {filteredAndSortedFiles.map((file) => {
                  const rowFigures = figuresAt(file, 0); // the row shows plate 1 (spec 6)
                  const rowPlates = plateSlices(file).length; // > 1 = the chip, and a carousel in the popup
                  const openCard = (e: ReactMouseEvent) => {
                    e.stopPropagation();
                    setCardPopupId(file.id);
                  };
                  return (
                  <div
                    key={file.id}
                    data-file-row
                    {...openHandlers(file, openPreview)}
                    {...dnd.fileDragProps(file)}
                    className={`grid grid-cols-subgrid col-span-full gap-4 px-4 py-3 items-center border-b border-bambu-dark-tertiary last:border-b-0 hover:bg-bambu-dark/50 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-bambu-green ${
                      selectedFiles.includes(file.id) ? 'bg-bambu-green/10' : ''
                    }`}
                  >
                    {/* Checkbox — the only select affordance (a plain row
                        click no longer toggles selection). */}
                    <button
                      type="button"
                      data-select-file
                      onClick={(e) => { e.stopPropagation(); handleFileSelect(file.id); }}
                      aria-pressed={selectedFiles.includes(file.id)}
                      aria-label={t('fileManager.selectFile', { defaultValue: 'Select file' })}
                      className={`w-5 h-5 rounded border-2 flex items-center justify-center cursor-pointer ${
                        selectedFiles.includes(file.id)
                          ? 'bg-bambu-green border-bambu-green'
                          : 'border-bambu-gray/50'
                      }`}
                    >
                      {selectedFiles.includes(file.id) && <Check className="w-3 h-3 text-black" strokeWidth={3} />}
                    </button>
                    {/* Name with thumbnail */}
                    <div className="flex items-center gap-3 min-w-0">
                      <div className="relative group/thumb">
                        <button
                          type="button"
                          onClick={openCard}
                          aria-label={t('fileManager.openCard', { name: file.print_name || file.filename })}
                          className="relative w-10 h-10 rounded bg-bambu-dark flex-shrink-0 overflow-hidden focus:outline-none focus:ring-1 focus:ring-bambu-green"
                        >
                          {file.thumbnail_path ? (
                            <QueuedImg
                              src={api.getLibraryFileThumbnailUrl(file.id, thumbnailVersions[file.id])}
                              alt=""
                              className="w-full h-full object-contain"
                            />
                          ) : (
                            <div className="w-full h-full flex items-center justify-center">
                              <FileBox className="w-5 h-5 text-bambu-gray/50" />
                            </div>
                          )}
                          {/* Regen overlay — list-mode variant; smaller
                              spinner (w-4 h-4) to fit the 40px thumb. */}
                          {isThumbnailBusy(file.id) && (
                            <div className="absolute inset-0 flex items-center justify-center bg-bambu-dark/70 backdrop-blur-sm pointer-events-none">
                              <Loader2 className="w-4 h-4 text-bambu-green animate-spin" />
                            </div>
                          )}
                        </button>
                        {/* Hover preview — popup's top-left corner anchors at
                            the thumbnail's bottom-right 1/3 point (i.e. 2/3
                            down and 2/3 right of the thumbnail). The popup
                            then extends down + to the right of that anchor. */}
                        {file.thumbnail_path && (
                          <div className="absolute top-2/3 left-2/3 z-50 hidden group-hover/thumb:block">
                            <div className="w-48 h-48 rounded-lg bg-bambu-dark-secondary border border-bambu-dark-tertiary shadow-xl overflow-hidden">
                              <QueuedImg
                                src={api.getLibraryFileThumbnailUrl(file.id, thumbnailVersions[file.id])}
                                alt={file.filename}
                                className="w-full h-full object-contain"
                              />
                            </div>
                          </div>
                        )}
                      </div>
                      <div className="min-w-0">
                        <button
                          type="button"
                          onClick={(e) => { e.stopPropagation(); handleOpenArchives(file); }}
                          data-hint={t('fileManager.viewPrintsOf', { name: file.print_name || file.filename })}
                          className="block w-full text-sm text-white truncate text-left hover:text-bambu-green hover:underline transition-colors cursor-pointer"
                        >
                          {file.print_name || file.filename}
                        </button>
                        {/* Per-file facts sit UNDER the name, the way the
                            archive list carries its small print — they describe
                            this one file, whereas the badge row to the right is
                            the shared tag vocabulary. Keeping them there put
                            two different kinds of thing in one row. */}
                        {(rowPlates > 1 ||
                          (rowFigures.object_count != null && rowFigures.object_count > 0) ||
                          rowFigures.filament_types.length > 0 ||
                          file.print_count > 0) && (
                          <div className="flex items-center gap-2 mt-0.5">
                            {/* «N plates» (spec 6): the visible answer to "how many" - and a
                                second door to the popup, where the paging lives. */}
                            {rowPlates > 1 && (
                              <button
                                type="button"
                                onClick={openCard}
                                className="flex items-center gap-1 text-[11px] text-bambu-gray hover:text-bambu-green transition-colors"
                                data-testid="plates-chip"
                              >
                                <Layers className="w-3 h-3" />
                                {t('fileManager.platesCount', { count: rowPlates })}
                              </button>
                            )}
                            {rowFigures.object_count != null && rowFigures.object_count > 0 && (
                              <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); setPreviewTarget({ id: file.id, plate: plateSlices(file)[0]?.index }); }}
                                className="flex items-center gap-1 text-[11px] text-bambu-gray hover:text-bambu-green transition-colors"
                                data-hint={t('library.plateObjects.open')}
                              >
                                <Box className="w-3 h-3" />
                                {rowFigures.object_count}
                                {file.skip_objects_supported && (
                                  <SkipObjectsIcon className="w-3 h-3 text-bambu-green/70" />
                                )}
                              </button>
                            )}
                            {rowFigures.filament_types.length > 0 && (
                              <span
                                className="text-[11px] text-bambu-gray truncate"
                                data-hint={t('fileManager.materials')}
                                data-testid="plate-materials"
                              >
                                {formatMaterials(rowFigures.filament_types)}
                              </span>
                            )}
                            {file.print_count > 0 && (
                              <button
                                type="button"
                                onClick={(e) => { e.stopPropagation(); handleOpenArchives(file); }}
                                aria-label={t('fileManager.printedTimes', { count: file.print_count })}
                                data-hint={t('fileManager.printedTimes', { count: file.print_count })}
                                className="flex items-center gap-1 text-[11px] text-bambu-gray hover:text-bambu-green transition-colors"
                              >
                                <History className="w-3 h-3" />
                                {file.print_count}
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                    {/* Uploaded By - only show when auth is enabled */}
                    {authEnabled && (
                      <div className="text-sm text-bambu-gray flex items-center gap-1">
                        {file.created_by_username ? (
                          <>
                            <User className="w-3 h-3" />
                            <span className="truncate">{file.created_by_username}</span>
                          </>
                        ) : (
                          '-'
                        )}
                      </div>
                    )}
                    {/* Composite badge row — same vocabulary + colours as
                        the grid view, just compact and reading
                        left-to-right (the row already scans LTR with
                        the rest of the table columns, so the format
                        chip leads from the left here, opposite of the
                        grid card's right-anchored layout).

                        Tags ONLY. The object and print counts used to sit here
                        too, on the argument that this was "where per-file facts
                        live" — but that conflated two things: a tag says what
                        KIND of file this is (shared vocabulary, and the chip row
                        above filters on it), while a count describes this one
                        file and nothing else. They now read under the name, the
                        way the archive list carries its small print. */}
                    <div className="flex items-center gap-1 flex-wrap">
                      <FileTagBadges tags={file.file_tags} compact direction="ltr" />
                      {/* #1268 — user-authored tag chips, inline in the same
                          cell (NOT a new subgrid column). Green pills, click
                          toggles the cross-cutting filter. */}
                      {(file.tags ?? []).map((tag) => (
                        <button
                          key={tag.id}
                          type="button"
                          onClick={(e) => { e.stopPropagation(); toggleTagFilter(tag.id); }}
                          className="text-[11px] px-1.5 py-0.5 rounded-full bg-bambu-green/15 text-bambu-green border border-bambu-green/30 hover:bg-bambu-green/25 transition-colors max-w-[12rem] truncate"
                          data-hint={tag.name}
                        >
                          {tag.name}
                        </button>
                      ))}
                    </div>
                    {/* Size — right-aligned, same convention as the
                        Archives list. */}
                    <div className="text-sm text-bambu-gray text-right">{formatFileSize(file.file_size)}</div>
                    {/* Date */}
                    <div className="text-sm text-bambu-gray truncate">{formatDateTime(fileActivityAt(file), timeFormat, dateFormat)}</div>
                    {/* Actions — right-aligned within the column. When more
                        buttons appear (e.g. swap-mode adds Layers + Box for
                        a sliced .gcode.3mf), the row grows to the LEFT
                        instead of pushing the whole column wider. */}
                    <div className="flex items-center justify-end gap-1" onClick={(e) => e.stopPropagation()}>
                      {/* Plate gallery — leftmost so the eye scans the row
                          left-to-right with the most "what's inside" action
                          first. Multi-plate 3MFs (sliced or unsliced
                          MakerWorld/project imports) qualify; matches grid
                          view's overlay condition. */}
                      {isMultiPlate(file) && (
                        <button
                          onClick={() => setGalleryTarget({ file })}
                          className="p-1.5 rounded transition-colors hover:bg-bambu-dark text-bambu-gray hover:text-bambu-green"
                          aria-label={t('fileManager.plateGallery')} data-hint={t('fileManager.plateGallery')}
                        >
                          <Layers className="w-4 h-4" />
                        </button>
                      )}
                      {/* Product link / unlink — sits with the other inline actions */}
                      {file.product_ids.length > 0 ? (
                        <LinkedMark
                          onManage={
                            canLinkFile(hasPermission, canModify, file.created_by_id) ? () => setLinkFile(file) : undefined
                          }
                          className="p-1.5 rounded bg-blue-500/20 flex items-center gap-1"
                          manageClassName="hover:bg-blue-500/30 transition-colors"
                          title={t(
                            canLinkFile(hasPermission, canModify, file.created_by_id)
                              ? 'fileManager.linkedToNProducts'
                              : 'fileManager.linkedToNProductsReadOnly',
                            { count: file.product_ids.length },
                          )}
                        >
                          <Link2 className="w-4 h-4 text-blue-600 dark:text-blue-400" />
                          <Briefcase className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" />
                          {file.product_ids.length > 1 && (
                            <span className="text-[10px] font-semibold text-blue-700 dark:text-blue-400">
                              ×{file.product_ids.length}
                            </span>
                          )}
                        </LinkedMark>
                      ) : canLinkFile(hasPermission, canModify, file.created_by_id) ? (
                        <button
                          onClick={() => setLinkFile(file)}
                          className="p-1.5 rounded transition-colors hover:bg-bambu-dark text-bambu-gray hover:text-bambu-green"
                          aria-label={t('fileManager.linkToProducts')} data-hint={t('fileManager.linkToProducts')}
                        >
                          <Link2 className="w-4 h-4" />
                        </button>
                      ) : null}
                      {/* Notes — always available, matches grid view's
                          overlay button (line 1029). MakerWorld imports and
                          unsliced project 3MFs deserve notes too. */}
                      <LibraryFileNotesButton fileId={file.id} initialCount={file.notes_count} variant="inline" />
                      <LibraryFileMarks
                        file={file}
                        variant="inline"
                        onPhotos={() => setDetailsFile(file)}
                        onVersionLag={() => setMigrationFile(file)}
                      />
                      {/* Print + Schedule — gated on isPrintable because they
                          send G-code to a printer. Unsliced 3MFs go through
                          the slice modal first (separate button further down). */}
                      {isPrintable(file) && (
                        <>
                          <button
                            onClick={() => hasPermission('printers:control') && setPrintFile(file)}
                            className={`p-1.5 rounded transition-colors ${
                              hasPermission('printers:control')
                                ? 'hover:bg-bambu-dark text-bambu-gray hover:text-bambu-green'
                                : 'text-bambu-gray/50 cursor-not-allowed'
                            }`}
                            aria-label={hasPermission('printers:control') ? t('common.print') : t('fileManager.noPermissionPrint')} data-hint={hasPermission('printers:control') ? t('common.print') : t('fileManager.noPermissionPrint')}
                            disabled={!hasPermission('printers:control')}
                          >
                            <Printer className="w-4 h-4" />
                          </button>
                          <button
                            onClick={() => hasPermission('queue:create') && scheduleOne(file)}
                            className={`p-1.5 rounded transition-colors ${
                              hasPermission('queue:create')
                                ? 'hover:bg-bambu-dark text-bambu-gray hover:text-bambu-green'
                                : 'text-bambu-gray/50 cursor-not-allowed'
                            }`}
                            aria-label={hasPermission('queue:create') ? t('fileManager.schedulePrint') : t('fileManager.noPermissionAddToQueue')} data-hint={hasPermission('queue:create') ? t('fileManager.schedulePrint') : t('fileManager.noPermissionAddToQueue')}
                            disabled={!hasPermission('queue:create')}
                          >
                            <Clock className="w-4 h-4" />
                          </button>
                        </>
                      )}
                      {hasModelViewer(file) && (
                        <button
                          onClick={() => setViewerFile(file)}
                          className="p-1.5 rounded transition-colors hover:bg-bambu-dark text-bambu-gray hover:text-bambu-green"
                          aria-label={t('fileManagerModal.threeView')} data-hint={t('fileManagerModal.threeView')}
                        >
                          <Box className="w-4 h-4" />
                        </button>
                      )}
                      <FileListActions
                        file={file}
                        t={t}
                        hasPermission={hasPermission}
                        canModify={canModify}
                        onPrint={setPrintFile}
                        onSchedule={scheduleOne}
                        onAddToOrder={openAddToOrder}
                        onSlice={setSliceFile}
                        onAssemble={assembleOne}
                        onRelayout={(f) => setAssembleMode({ kind: 'relayout', fileId: f.id, filename: f.filename })}
                        onOpenInSlicer={handleOpenInSlicer}
                        useSlicerApi={settings?.use_slicer_api ?? false}
                        desktopSlicer={preferredSlicer}
                        onPreview3d={setViewerFile}
                        onViewImage={setImageFile}
                        onViewPdf={setPdfFile}
                        onDetails={setDetailsFile}
                        onNewVersion={setNewVersionFile}
                        onModelCard={setModelCardFile}
                            onDownload={handleDownload}
                        onRename={(f) => setRenameItem({ type: 'file', id: f.id, name: f.filename })}
                        onSwapDeclaration={setSwapDeclarationFile}
                        onGenerateThumbnail={handleGenerateThumbnail}
                        onCancelThumbnail={handleCancelThumbnail}
                        thumbnailJobActive={stepJobs.activeFileIds.has(file.id)}
                        onMove={setMoveFile}
                        onTags={(f, anchor) => setTagsPopover({ file: f, anchor })}
                        onDelete={(id) => setDeleteConfirm({ type: 'file', id })}
                      />
                    </div>
                  </div>
                  );
                })}
              </div>
            </div>
          )}
          {/* Paging — same PaginationBar component as the Archives list,
              under the rows rather than above them. */}
          {meta && (
            <PaginationBar
              page={meta.current_page}
              totalPages={meta.last_page}
              perPage={perPage}
              total={meta.total}
              items={t('fileManager.fileCount', { count: meta.total })}
              variant="bare"
              // Default 50 isn't in PaginationBar's own [12,24,48,96] — the
              // select would render with nothing selected on first load.
              // 200 matches the backend's `per_page` upper bound (le=200).
              perPageOptions={[25, 50, 100, 200]}
              // Selection is page-scoped — a row ticked on page 1 is not on
              // screen once page 2 renders, and leaving it selected would
              // hand the bulk bar (Move / Delete / Tag) an ID for a row the
              // operator can no longer see, ticked or not.
              onPageChange={(newPage) => {
                setPage(newPage);
                setSelectedFiles([]);
              }}
              onPerPageChange={(size) => {
                setPerPage(size);
                setPage(1);
              }}
            />
          )}
        </div>

        {/* README rail (#2520) — a collapsible right-hand column of the same
            row as the folder tree and the file list, so the markdown sits
            BESIDE the files instead of above them; as a full-width block it
            pushed the model cards below the fold. Stacks on top on narrow
            screens via `order-first`. Auto-hides when the folder has no
            markdown, so folders without one pay no UI cost (#1268). */}
        {selectedFolder && <FolderReadmePanel folderId={selectedFolder.id} />}
      </div>

      {/* Modals */}
      {/* Page-level rather than per-row: the list view renders rows inline in
          this component's map, so there is no row component to hold the state
          the way FileCard does for the grid. */}
      {previewTarget != null && (
        <PlateObjectsPreviewModal
          source="library"
          id={previewTarget.id}
          initialPlate={previewTarget.plate}
          isOpen
          onClose={() => setPreviewTarget(null)}
        />
      )}
      {galleryTarget && (
        <LibraryPlateGalleryModal
          fileId={galleryTarget.file.id}
          filename={galleryTarget.file.print_name || galleryTarget.file.filename}
          initialPlateIndex={galleryTarget.plateIndex}
          onClose={() => setGalleryTarget(null)}
          onAddToOrder={
            galleryTarget.file.plan_eligible && hasPermission('orders:update')
              ? (plateIndex) => openAddToOrder(galleryTarget.file, plateIndex)
              : undefined
          }
        />
      )}
      {addToOrderTarget && (
        <AddToOrderDialog
          preselectPlate={{ file: plateFileOf(addToOrderTarget.file), plateIndex: addToOrderTarget.plateIndex }}
          onClose={() => setAddToOrderTarget(null)}
        />
      )}
      {/* The list's card popup (spec 6). The card opens its own dialogs -
          gallery, object preview, the actions menu - and those stack above this
          one; the modal stack owns that ordering. */}
      {cardPopupFile && (
        <Modal
          onClose={() => setCardPopupId(null)}
          labelledBy={cardPopupHeadingId}
          size="xs"
          header={
            <h3 id={cardPopupHeadingId} className="text-sm font-semibold text-white truncate">
              {cardPopupFile.print_name || cardPopupFile.filename}
            </h3>
          }
        >
          <div className="p-4">{renderFileCard(cardPopupFile)}</div>
        </Modal>
      )}
      {showNewFolderModal && (
        <NewFolderModal
          // Inside a WRITABLE external the backend creates a real directory
          // on the share (mirroring upload semantics). A READ-ONLY external
          // cannot take one, so the folder goes to the library root and the
          // modal says so — the freshly linked external is auto-selected,
          // which is exactly how folders used to land somewhere unnoticed.
          parentId={selectedFolder?.is_external && selectedFolder.external_readonly ? null : selectedFolderId}
          parentName={
            selectedFolder?.is_external && selectedFolder.external_readonly
              ? null
              : (selectedFolder?.name ?? null)
          }
          externalRedirected={!!(selectedFolder?.is_external && selectedFolder.external_readonly)}
          onClose={() => setShowNewFolderModal(false)}
          onSave={(data) => createFolderMutation.mutate(data)}
          isLoading={createFolderMutation.isPending}
          t={t}
        />
      )}

      {showExternalFolderModal && (
        <ExternalFolderModal
          onClose={() => setShowExternalFolderModal(false)}
          onSave={(data) => createExternalFolderMutation.mutate(data)}
          isLoading={createExternalFolderMutation.isPending}
          t={t}
        />
      )}

      {showMoveModal && folders && (
        <MoveFilesModal
          folders={folders}
          files={(files ?? []).filter((f) => selectedFiles.includes(f.id))}
          currentFolderId={selectedFolderId}
          canChangeProducts={hasPermission('products:update')}
          onClose={() => setShowMoveModal(false)}
          onMove={(folderId) => moveFilesMutation.mutate({ fileIds: selectedFiles, folderId })}
          isLoading={moveFilesMutation.isPending}
          t={t}
        />
      )}

      {/* Same dialog, one file. Reusing it rather than building a single-file
          twin keeps one definition of "where can this go". */}
      {moveFile && folders && (
        <MoveFilesModal
          folders={folders}
          files={[moveFile]}
          currentFolderId={selectedFolderId}
          canChangeProducts={hasPermission('products:update')}
          onClose={() => setMoveFile(null)}
          onMove={(folderId) => {
            moveFilesMutation.mutate({ fileIds: [moveFile.id], folderId });
            setMoveFile(null);
          }}
          isLoading={moveFilesMutation.isPending}
          t={t}
        />
      )}

      {moveFolderTarget && folders && (
        <MoveFolderModal
          folder={moveFolderTarget}
          folders={folders}
          onMove={(parentId) => moveFolderMutation.mutateAsync({ id: moveFolderTarget.id, parentId })}
          onClose={() => setMoveFolderTarget(null)}
        />
      )}

      {tagsPopover && (
        <FileTagsPopover
          file={tagsPopover.file}
          anchor={tagsPopover.anchor}
          onClose={() => setTagsPopover(null)}
        />
      )}

      {showUploadModal && (
        <FileUploadModal
          folderId={selectedFolderId}
          onClose={() => {
            setShowUploadModal(false);
            setDroppedFiles([]);
          }}
          onUploadComplete={handleUploadComplete}
          onThumbnailJobs={stepJobs.track}
          initialFiles={droppedFiles.length > 0 ? droppedFiles : undefined}
          askNewVersion
        />
      )}

      {showPurgeModal && (
        <PurgeOldFilesModal onClose={() => setShowPurgeModal(false)} />
      )}

      {/* #1268 — user-authored tag catalog CRUD + bulk-tag picker. */}
      <LibraryTagsModal
        open={showTagsModal}
        onClose={() => setShowTagsModal(false)}
      />
      <BulkTagsPickerModal
        open={showBulkTagsModal}
        fileIds={selectedFiles}
        onClose={() => setShowBulkTagsModal(false)}
      />

      {linkFolder && (
        <LinkToProductsModal kind="folder" item={linkFolder} onClose={() => setLinkFolder(null)} />
      )}

      {linkFile && (
        <LinkToProductsModal kind="file" item={linkFile} onClose={() => setLinkFile(null)} />
      )}

      {deleteConfirm && (
        <ConfirmModal
          title={
            deleteConfirm.type === 'folder'
              ? t('fileManager.deleteFolder')
              : deleteConfirm.type === 'bulk'
              ? t('fileManager.deleteFilesCount', { count: deleteConfirm.count })
              : t('fileManager.deleteFile')
          }
          message={
            deleteConfirm.type === 'folder'
              ? t('fileManager.deleteFolderConfirm')
              : deleteConfirm.type === 'bulk'
              ? t('fileManager.deleteFilesConfirm', { count: deleteConfirm.count })
              : t('fileManager.deleteFileConfirm')
          }
          confirmText={t('common.delete')}
          variant="danger"
          isLoading={isDeleting}
          loadingText={t('fileManager.deleting')}
          onConfirm={handleDeleteConfirm}
          onCancel={() => setDeleteConfirm(null)}
        >
          {/* A queued print that already keeps its own copy of the file survives
              this delete and still prints; one that is still reading the file
              goes with it. Counted per row, because a bulk selection is usually
              a mix of both (spec §10).

              ⚠️ A folder delete gets no COUNT — the ids of what is inside it are
              not here and nothing counts queued work under a folder — but it is
              not silent either: `deleteFolderConfirm` states the consequence in
              words, including the half that surprises people. The trash being
              reversible does not cover the queue: restoring a file clears its
              `deleted_at` and un-cancels nothing. */}
          {deleteConfirm.type === 'folder' ? undefined : (
            <QueueSpoolDeleteNote
              libraryFileIds={deleteConfirm.type === 'bulk' ? selectedFiles : [deleteConfirm.id]}
            />
          )}
        </ConfirmModal>
      )}

      {printFile && (
        <PrintModal
          mode="reprint"
          libraryFileId={printFile.id}
          archiveName={printFile.print_name || printFile.filename}
          onClose={() => setPrintFile(null)}
          onSuccess={() => {
            setPrintFile(null);
            queryClient.invalidateQueries({ queryKey: ['library-files'] });
            queryClient.invalidateQueries({ queryKey: ['archives'] });
          }}
        />
      )}

      {sliceFile && (
        <SliceModal
          // An assembled file (the one the row offers "Re-layout" for) lets the
          // dialog read which presets it was built from.
          source={{
            kind: 'libraryFile',
            id: sliceFile.id,
            filename: sliceFile.filename,
            assembled: sliceFile.can_relayout === true,
          }}
          onClose={() => setSliceFile(null)}
        />
      )}

      {printMultiFile && (
        <PrintModal
          mode="reprint"
          libraryFileId={printMultiFile.id}
          archiveName={printMultiFile.print_name || printMultiFile.filename}
          onClose={() => setPrintMultiFile(null)}
          onSuccess={() => {
            setPrintMultiFile(null);
            setSelectedFiles([]);
            queryClient.invalidateQueries({ queryKey: ['library-files'] });
            queryClient.invalidateQueries({ queryKey: ['archives'] });
          }}
        />
      )}

      {queueSequence && (
        <QueueSequencer
          // The sequencer takes the least a file must say about itself, so the
          // drop zones can feed it a freshly-uploaded {id, name} without
          // inventing a whole list row.
          files={queueSequence.files.map((f) => ({ id: f.id, name: f.print_name || f.filename }))}
          onDone={(remaining) => {
            const { fromSelection } = queueSequence;
            setQueueSequence(null);
            // What is left over stays ticked: the selection is the record of
            // what still has to be distributed. Everything queued → empty.
            if (fromSelection) setSelectedFiles(remaining.map((f) => f.id));
            queryClient.invalidateQueries({ queryKey: ['library-files'] });
            invalidateQueueViews(queryClient);
            queryClient.invalidateQueries({ queryKey: ['archives'] });
          }}
          // N03: files of several printer models can go to Calculate instead, which
          // splits the same parts between the models. Its own door's rule: orders:create,
          // and only the 3MF containers it can read.
          onComputeOrder={
            hasPermission('orders:create')
              ? (fileIds) => {
                  const plannable = (files ?? []).filter((f) => fileIds.includes(f.id) && is3mf(f)).map((f) => f.id);
                  if (plannable.length > 0) setPlanFiles(plannable);
                }
              : undefined
          }
        />
      )}

      {planFiles && <PlanFromFilesModal fileIds={planFiles} onClose={() => setPlanFiles(null)} />}

      {assembleMode && (
        <AssembleProjectModal
          mode={assembleMode}
          onClose={() => setAssembleMode(null)}
          onOpenFile={(id) => {
            setSelectedFiles([id]);
            setAssembleMode(null);
          }}
          onSliceFile={
            // The file rows' own gate for in-app slicing: the sidecar is on and
            // the user may write the sliced file. The same SliceModal opens —
            // OVER the summary, which stays: an assembly can write several
            // files and the others' "Slice" buttons must outlive the first
            // slice, and closing the Slice dialog gives the focus back to the
            // button that opened it instead of leaving it on <body>.
            (settings?.use_slicer_api ?? false) && hasPermission('library:upload')
              ? (id, filename) => setSliceFile({ id, filename, can_relayout: true })
              : undefined
          }
        />
      )}

      {modelCardFile && (
        <ModelCardModal
          source={{
            kind: 'file',
            id: modelCardFile.id,
            name: modelCardFile.print_name || modelCardFile.filename,
            linkedProductIds: modelCardFile.product_ids ?? [],
          }}
          onClose={() => setModelCardFile(null)}
        />
      )}

      {viewerFile && (
        <ModelViewerModal
          libraryFileId={viewerFile.id}
          title={viewerFile.print_name || viewerFile.filename}
          fileType={viewerFile.file_type}
          onClose={() => setViewerFile(null)}
          // "Prepare 3D" in the viewer makes the file's picture too: show it afresh, as the page's own jobs do
          onStepMeshPrepared={(fileId) => {
            setThumbnailVersions((prev) => ({ ...prev, [fileId]: Date.now() }));
            queryClient.invalidateQueries({ queryKey: ['library-files'] });
          }}
          onSliceWithBamDude={
            // Mirror the file-row Cog gate: only offer in-app slicing on a
            // sliceable source the user may upload. ModelViewerModal itself
            // gates on settings.use_slicer_api.
            isSliceable(viewerFile) && hasPermission('library:upload')
              ? () => {
                  const f = viewerFile;
                  setViewerFile(null);
                  setSliceFile(f);
                }
              : undefined
          }
        />
      )}

      {imageFile && (
        <ImagePreviewModal
          src={api.getLibraryFileImageUrl(imageFile.id)}
          title={imageFile.print_name || imageFile.filename}
          fileSize={imageFile.file_size}
          onClose={() => setImageFile(null)}
        />
      )}

      {pdfFile && (
        <PdfPreviewModal
          fileId={pdfFile.id}
          title={pdfFile.print_name || pdfFile.filename}
          fileSize={pdfFile.file_size}
          onClose={() => setPdfFile(null)}
          onDownload={() => handleDownload(pdfFile.id)}
        />
      )}

      {detailsFile && (
        <LibraryFileDetailsModal
          file={detailsFile}
          canEdit={canModify('library', 'update', detailsFile.created_by_id)}
          onClose={() => setDetailsFile(null)}
          timeFormat={timeFormat}
          dateFormat={dateFormat}
        />
      )}

      {newVersionFile && (
        <NewVersionDialog
          fileId={newVersionFile.id}
          fileName={newVersionFile.filename}
          mode="upload"
          onClose={() => setNewVersionFile(null)}
        />
      )}

      {migrationFile && (
        <VersionMigrationModal
          fileId={migrationFile.id}
          fileName={migrationFile.filename}
          onClose={() => setMigrationFile(null)}
        />
      )}

      {swapDeclarationFile && (
        <SwapDeclarationModal
          kind="library"
          id={swapDeclarationFile.id}
          name={swapDeclarationFile.filename}
          canDeclare={canModify('library', 'update', swapDeclarationFile.created_by_id)}
          onClose={() => setSwapDeclarationFile(null)}
        />
      )}

      {renameItem && (
        <RenameModal
          type={renameItem.type}
          currentName={renameItem.name}
          onClose={() => setRenameItem(null)}
          onSave={(newName) => {
            if (renameItem.type === 'file') {
              renameFileMutation.mutate({ id: renameItem.id, filename: newName });
            } else {
              renameFolderMutation.mutate({ id: renameItem.id, name: newName });
            }
          }}
          isLoading={renameFileMutation.isPending || renameFolderMutation.isPending}
          t={t}
        />
      )}
    </div>
  );
}
