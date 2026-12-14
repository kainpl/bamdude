import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Download, Loader2, Printer, Search, FileText } from 'lucide-react';
import { SelectionBox } from './SelectionBox';
import { api, type InventorySpool, type LabelPictureDpi, type LabelTemplate } from '../api/client';
import { getSwatchStyle } from '../utils/colors';
import { Button } from './Button';
import { Modal } from './Modal';
import { Select } from './Select';
import { CardSelect, type CardOption } from './labels/CardSelect';
import { LabelPicturePreview } from './labels/LabelPicturePreview';
import { useToast } from '../contexts/ToastContext';
import { useMutation, useQuery } from '@tanstack/react-query';
import type { LabelDevice } from '../api/client';
import { DEFAULT_SPOOL_DISPLAY_TEMPLATE, formatSpoolDisplayName } from '../utils/spoolName';
import { labelMediaName } from '../utils/labelMedia';

/** Subset of InventorySpool the modal needs. The label name is composed via
 *  ``formatSpoolDisplayName`` against ``spoolDisplayTemplate`` so the bold
 *  central label line matches the user's Inventory naming-template setting —
 *  see ``utils/spoolName.ts`` for the placeholder registry. */
type SpoolForLabel = InventorySpool;

interface LabelTemplatePickerModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** All spools the modal can choose from. Typically the page's current
   *  filter result so the modal stays consistent with what the user sees. */
  availableSpools: SpoolForLabel[];
  /** IDs to pre-check when the modal opens. Per-card icon passes a single ID;
   *  the bulk header button passes every visible ID so the user lands in
   *  "all checked" and refines downward. */
  initialSelectedIds: number[];
  spoolmanMode: boolean;
  /** User's spool naming template (settings.spool_display_template). The
   *  composed name per spool is forwarded to the backend so the label PDF
   *  reflects the same naming rules as the on-screen list. */
  spoolDisplayTemplate?: string;
}

/** How a batch is going out. ``driver`` is the OS print driver — a PDF, which
 *  may be one label per page or a whole sheet of them, and may be in colour.
 *  ``device`` is a thermal printer on somebody's desk, reached through the
 *  bridge running there. */
type PrintRoute = 'driver' | 'device';

/** How the last driver print went out, kept per browser.
 *
 *  Somebody with one box of sheets picks the same paper and the same design
 *  every time. ⚠️ Ids, so everything read back is checked against the catalogue
 *  before it is used — a remembered row that is gone, or a design that stopped
 *  fitting its paper, is dropped without a word. Only the driver route is
 *  remembered: a desk printer prints on the click, and a design chosen for it
 *  on somebody's behalf is a label nobody looked at. */
const MEMORY_KEY = 'bamdude-label-print-dialog';

interface RememberedPrint {
  sheetId: number | null;
  templateId: number | null;
  start: string;
}

function readRemembered(): RememberedPrint | null {
  try {
    const raw = window.localStorage.getItem(MEMORY_KEY);
    if (!raw) return null;
    const stored = JSON.parse(raw) as Partial<RememberedPrint> | null;
    if (!stored || typeof stored !== 'object') return null;
    return {
      sheetId: typeof stored.sheetId === 'number' ? stored.sheetId : null,
      templateId: typeof stored.templateId === 'number' ? stored.templateId : null,
      start: typeof stored.start === 'string' ? stored.start : '1',
    };
  } catch {
    // Storage blocked, cleared mid-read, or holding something else: no memory.
    return null;
  }
}

function remember(print: RememberedPrint): void {
  try {
    window.localStorage.setItem(MEMORY_KEY, JSON.stringify(print));
  } catch {
    // A private window or a full quota — the print already happened.
  }
}

/**
 * Show the finished PDF in a tab. What happens to it is the person's call —
 * print it, save it, or look and close it.
 *
 * ⚠️ **The tab is opened by the CLICK, not by the response.** Rendering a sheet
 * takes a round trip, and by the time it lands the user gesture has expired: a
 * ``window.open`` there is a popup, blocked by default, and the code fell
 * through to a download nobody asked for. So the blank tab is claimed
 * synchronously and pointed at the blob when it arrives.
 *
 * ⚠️ Do NOT pass `noopener,noreferrer`: per the WindowFeatures spec, `noopener`
 * forces window.open to return `null` even on success, which made the popup
 * fallback fire on EVERY click — the blob tab opened AND a second copy
 * downloaded as bamdude-labels.pdf. Two identical PDFs per click, issue #1628.
 * The blob is same-origin, the destination is a passive PDF tab with no script
 * context, and `noreferrer` is a no-op for blob URLs.
 */
function claimTab(): Window | null {
  return window.open('', '_blank');
}

function showPdfInTab(tab: Window | null, blob: Blob): void {
  // A blob with no type is downloaded rather than displayed, whatever the
  // response said — Content-Disposition describes the response, not a blob URL
  // built from its bytes.
  const pdf = blob.type === 'application/pdf' ? blob : new Blob([blob], { type: 'application/pdf' });
  const url = window.URL.createObjectURL(pdf);

  if (tab) {
    tab.location.href = url;
  } else {
    // Popups blocked even for the click itself. A download is worse than a tab
    // but much better than nothing happening at all.
    const a = document.createElement('a');
    a.href = url;
    a.download = 'bamdude-labels.pdf';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }
  setTimeout(() => window.URL.revokeObjectURL(url), 60_000);
}

/** The resolutions a label is saved as a picture at: the two thermal heads in
 *  common use and an office printer. The server takes exactly these. */
const PICTURE_DPIS: LabelPictureDpi[] = [203, 300, 600];

/** What the dialog's preview is drawn at: 8 dots per millimetre, a thermal
 *  head's own resolution and plenty for a screen. */
const PREVIEW_DPI: LabelPictureDpi = 203;

/** Hand a finished file to the browser's downloads. Nothing to look at first —
 *  a picture is for another program — so no tab is involved. */
function saveFile(blob: Blob, filename: string): void {
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => window.URL.revokeObjectURL(url), 60_000);
}

// Thin wrapper over ``getSwatchStyle`` from utils/colors so the modal's render
// sites keep their existing call shape. Transparent (alpha=00) spools now
// render as a checkerboard pattern instead of collapsing to solid black
// (#1545).
function swatchStyle(rgba: string | null | undefined): React.CSSProperties {
  return getSwatchStyle(rgba);
}

/** Build a lowercased haystack that the search input matches against. */
function searchableText(s: SpoolForLabel, displayName: string): string {
  return [displayName, s.color_name, s.material, s.subtype, s.brand, `#${s.id}`]
    .filter(Boolean)
    .join(' ')
    .toLowerCase();
}

type SortMode = 'id' | 'color';

/** Sort key for the "by colour" mode (upstream Bambuddy #1410).
 *
 * Returns a 2-tuple so JS array compare does the right thing without
 * spelling out a comparator: ``[bucket, position]``. Chromatic colours
 * (saturation above the threshold) go in bucket 0 ordered by HSL hue,
 * so the sheet reads as a continuous rainbow. Achromatic colours
 * (white / grey / black, plus missing / invalid rgba) go in bucket 1
 * ordered by lightness so the neutrals trail at the end of the
 * rainbow going dark → light. Multi-colour spools sort on their
 * primary ``rgba``; their ``extra_colors`` stripe is still rendered
 * on the label itself but doesn't drive the sort.
 */
function colorSortKey(rgba: string | null | undefined): [number, number] {
  if (!rgba) return [1, 0]; // unknown colour — bucket with neutrals at black
  const cleaned = rgba.replace(/^#/, '').slice(0, 6);
  if (cleaned.length !== 6) return [1, 0];
  const r = parseInt(cleaned.slice(0, 2), 16);
  const g = parseInt(cleaned.slice(2, 4), 16);
  const b = parseInt(cleaned.slice(4, 6), 16);
  if ([r, g, b].some(Number.isNaN)) return [1, 0];

  const rn = r / 255;
  const gn = g / 255;
  const bn = b / 255;
  const max = Math.max(rn, gn, bn);
  const min = Math.min(rn, gn, bn);
  const l = (max + min) / 2;
  const delta = max - min;
  // Saturation in the HSL definition. Achromatic cutoff at 0.1 is
  // generous — matches what feels "grey enough" to a user picking
  // colours, without sending dark muted colours like deep navy into
  // the neutrals bucket.
  const s = delta === 0 ? 0 : delta / (1 - Math.abs(2 * l - 1));
  if (s < 0.1) return [1, l]; // neutrals: ordered black → white

  let h = 0;
  if (max === rn) h = ((gn - bn) / delta) % 6;
  else if (max === gn) h = (bn - rn) / delta + 2;
  else h = (rn - gn) / delta + 4;
  h = h * 60;
  if (h < 0) h += 360;
  return [0, h]; // chromatic: ordered by hue 0..360
}

export function LabelTemplatePickerModal({
  isOpen,
  onClose,
  availableSpools,
  initialSelectedIds,
  spoolmanMode,
  spoolDisplayTemplate,
}: LabelTemplatePickerModalProps) {
  const { t } = useTranslation();
  const headingId = useId();
  const { showToast } = useToast();
  // The design being printed, by id — the dialog used to hold one of six
  // hard-coded names here, which is what kept the catalogue invisible.
  const [pending, setPending] = useState<number | null>(null);
  // Which way this batch is going out, once there is a choice to make. Stays
  // null until somebody picks; when there is no desk printer to pick, the
  // question is never asked and the driver is simply what happens.
  const [route, setRoute] = useState<PrintRoute | null>(null);
  const [sheetId, setSheetId] = useState<number | null>(null);
  // The first free cell of a half-used sheet (upstream #2879). Kept as the
  // typed text so an emptied field is not silently read as 0 or 1.
  const [startInput, setStartInput] = useState('1');
  const [deviceTemplateId, setDeviceTemplateId] = useState<number | null>(null);
  // ⚠️ Separate from the device one, because null means different things:
  // here it is 'nothing chosen yet' and there it is 'match the loaded stock'.
  const [driverTemplateId, setDriverTemplateId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [search, setSearch] = useState('');
  const [materialFilter, setMaterialFilter] = useState<string>('');
  // #1410: session-only sort toggle. Resets to 'id' each time the modal
  // opens. ``handlePick`` sends the queue order matching this sort, so
  // 'color' produces a label sheet ordered by hue (rainbow + neutrals).
  const [sortMode, setSortMode] = useState<SortMode>('id');
  // #1870: session-only monochrome toggle for black & white thermal printers.
  // Resets to off each time the modal opens.
  const [monochrome, setMonochrome] = useState(false);
  // Saving as pictures: the resolution, and whether a save is under way.
  const [pictureDpi, setPictureDpi] = useState<LabelPictureDpi>(300);
  const [saving, setSaving] = useState(false);

  // Devices are only asked for while the modal is open, and only listed when
  // adopted — an unadopted one would be an option that silently refuses.
  const { data: settings } = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences, enabled: isOpen });
  const deviceLabels = Boolean(settings?.device_labels_enabled);
  const { data: allDevices } = useQuery({
    queryKey: ['label-devices'],
    queryFn: api.getLabelDevices,
    enabled: isOpen && deviceLabels,
  });
  const devices = (allDevices ?? []).filter((d: LabelDevice) => d.enabled);

  // The catalogue, which is the whole point: adding a design adds an option
  // here, and renaming one renames it. Sheets are paper and only ever apply to
  // the driver — a thermal printer feeds a roll, not a page of stickers.
  const { data: templates } = useQuery({
    queryKey: ['label-templates'],
    queryFn: api.getLabelTemplates,
    enabled: isOpen,
  });
  const { data: sheets } = useQuery({
    queryKey: ['label-sheets'],
    queryFn: api.getLabelSheets,
    enabled: isOpen,
  });

  // A route step nobody can answer is a step that only costs a click.
  const routeIsAChoice = deviceLabels && devices.length > 0;
  const effectiveRoute: PrintRoute | null = routeIsAChoice ? route : 'driver';
  const wantedTarget = effectiveRoute === 'device' ? 'thermal' : 'driver';
  const designs = (templates ?? []).filter((row) => row.target === wantedTarget);
  const sheet = (sheets ?? []).find((row) => row.id === sheetId) ?? null;

  /** Why this printer cannot take the chosen design, or null if it can.
   *
   * ⚠️ Asked per PRINTER, not once per design. Two desk printers can have
   * different stock loaded, so "does not fit" is a fact about a pair — showing
   * it on the design alone would be wrong as soon as there are two machines.
   *
   * ⚠️ The SERVER says which designs fit (``fitting_design_ids``); nothing is
   * compared here. This dialog once carried its own half millimetre, the print
   * a different one, and it offered what the print then refused. A printer
   * that has not reported its cassette answers ``null`` and is not judged at
   * all — it cannot rule on what it was never told.
   */
  const cassetteComplaint = (device: LabelDevice): string | null => {
    const design = designs.find((row) => row.id === deviceTemplateId);
    if (!design || device.fitting_design_ids === null) return null;
    const fits = device.fitting_design_ids.includes(design.id);
    if (fits) return null;
    // A network printer's stock is the tape a person set, turned or not.
    if (device.network) {
      return t('inventory.labels.doesNotFitMedia', {
        w: design.width_mm,
        h: design.height_mm,
        media: labelMediaName(device.media, t),
      });
    }
    return t('inventory.labels.doesNotFitCassette', {
      w: design.width_mm,
      h: design.height_mm,
      cw: device.cassette_width_mm,
      ch: device.cassette_height_mm,
    });
  };

  /** Why this design cannot go on the chosen paper, or null if it can.
   *
   * ⚠️ Said here as well as refused there. A design prints at its own size or
   * not at all — fractional scaling of a label destroys bar ratios silently —
   * so the honest answer is a sentence, and it is cheaper to read it before
   * clicking than after. Whether it fits is the server's answer, read off the
   * sheet — the same function a print is refused by. */
  const cellComplaint = (design: { id: number; width_mm: number; height_mm: number }): string | null => {
    if (!sheet) return null;
    const fits = sheet.fitting_design_ids.includes(design.id);
    return fits
      ? null
      : t('inventory.labels.doesNotFitCell', {
          w: design.width_mm,
          h: design.height_mm,
          cw: sheet.cell_width_mm,
          ch: sheet.cell_height_mm,
        });
  };

  const [sending, setSending] = useState<number | null>(null);
  const send = useMutation({ mutationFn: api.createLabelJobs });


  const effectiveTemplate = spoolDisplayTemplate || DEFAULT_SPOOL_DISPLAY_TEMPLATE;

  // Sync from caller and reset transient state on open. Intentionally not
  // reactive to props while open — once the user starts editing we don't want
  // a parent re-render to clobber their selection / filter / search.
  useEffect(() => {
    if (isOpen) {
      const allowed = new Set(availableSpools.map((s) => s.id));
      setSelectedIds(new Set(initialSelectedIds.filter((id) => allowed.has(id))));
      setSearch('');
      setMaterialFilter('');
      setSortMode('id');
      setMonochrome(false);
      setPending(null);
      setSending(null);
      setSaving(false);
      setPictureDpi(300);
      setRoute(null);
      setSheetId(null);
      setStartInput('1');
      setDeviceTemplateId(null);
      setDriverTemplateId(null);
      restored.current = false;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // Once per opening, and only when the catalogue has arrived: what is
  // remembered is two ids and a cell, and each is worth only what the lists
  // say about it now.
  const restored = useRef(false);
  useEffect(() => {
    if (!isOpen || restored.current || !templates || !sheets) return;
    restored.current = true;
    const last = readRemembered();
    if (!last) return;

    const paper = sheets.find((row) => row.id === last.sheetId) ?? null;
    if (paper) {
      setSheetId(paper.id);
      const cell = Number(last.start);
      if (Number.isInteger(cell) && cell >= 1 && cell <= paper.cols * paper.rows) setStartInput(last.start);
    }
    const drawn = templates.find((row) => row.id === last.templateId && row.target === 'driver') ?? null;
    if (drawn && (!paper || paper.fitting_design_ids.includes(drawn.id))) setDriverTemplateId(drawn.id);
  }, [isOpen, templates, sheets]);

  const sortedSpools = useMemo(() => {
    const copy = [...availableSpools];
    if (sortMode === 'color') {
      copy.sort((a, b) => {
        const ka = colorSortKey(a.rgba);
        const kb = colorSortKey(b.rgba);
        if (ka[0] !== kb[0]) return ka[0] - kb[0];
        if (ka[1] !== kb[1]) return ka[1] - kb[1];
        // Stable tiebreaker on ID so identical colours print in a
        // deterministic order across renders.
        return a.id - b.id;
      });
      return copy;
    }
    copy.sort((a, b) => a.id - b.id);
    return copy;
  }, [availableSpools, sortMode]);

  // Pre-compose the display name per spool once, used for both rendering and search.
  const displayNameById = useMemo(() => {
    const map = new Map<number, string>();
    for (const s of sortedSpools) {
      map.set(s.id, formatSpoolDisplayName(s, effectiveTemplate));
    }
    return map;
  }, [sortedSpools, effectiveTemplate]);

  // Material chips are derived from the *full* available set so they stay
  // stable when search/material filter narrows the visible list.
  const materials = useMemo(() => {
    const set = new Set<string>();
    for (const s of sortedSpools) {
      if (s.material) set.add(s.material.toUpperCase());
    }
    return [...set].sort();
  }, [sortedSpools]);

  const visibleSpools = useMemo(() => {
    const q = search.trim().toLowerCase();
    return sortedSpools.filter((s) => {
      if (materialFilter && (s.material || '').toUpperCase() !== materialFilter) return false;
      if (q && !searchableText(s, displayNameById.get(s.id) || '').includes(q)) return false;
      return true;
    });
  }, [sortedSpools, search, materialFilter, displayNameById]);

  const allVisibleChecked =
    visibleSpools.length > 0 && visibleSpools.every((s) => selectedIds.has(s.id));

  if (!isOpen) return null;

  const selectedCount = selectedIds.size;
  const noSelection = selectedCount === 0;

  function toggleOne(id: number) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function selectAllVisible() {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      for (const s of visibleSpools) next.add(s.id);
      return next;
    });
  }

  function deselectVisible() {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      for (const s of visibleSpools) next.delete(s.id);
      return next;
    });
  }

  function clearAll() {
    setSelectedIds(new Set());
  }

  /**
   * Queue one label per selected spool on a desk printer.
   *
   * ⚠️ No template is named. The server picks the design matching the stock
   * the printer says is loaded, and refuses if nothing matches — which is a
   * better answer than this modal guessing, because only the printer knows
   * what is actually in it.
   */

  /** Paper: one label to a page, or one of the sheet geometries that exist.
   *
   * ⚠️ ``null`` is a real answer here, not "unset" — most label printing is one
   * per page, so it leads. */
  const paperOptions: CardOption[] = [
    { id: null, title: t('inventory.labels.sheet.none') },
    ...(sheets ?? []).map((row) => ({
      id: row.id,
      title: row.name,
      description: t(`labelSheets.page.${row.page_size}`, { defaultValue: row.page_size }),
      meta: `${row.cols}×${row.rows}`,
    })),
  ];

  const asOption = (design: LabelTemplate, complaint: string | null): CardOption => ({
    id: design.id,
    title: design.name,
    description: design.description,
    meta: `${design.width_mm}×${design.height_mm}`,
    complaint,
  });

  /** ⚠️ The driver list opens on a placeholder, not on the first design. The
   * print button is a deliberate act and it should not arrive pre-aimed at
   * whatever happens to sort first. */
  const driverOptions: CardOption[] = [
    { id: null, title: t('inventory.labels.pickDesign') },
    ...designs.map((design) => asOption(design, cellComplaint(design))),
  ];

  /** ⚠️ ``null`` means something else here: let the server match the design to
   * the stock the printer reports. That is a choice somebody can want, so it is
   * not a placeholder and printing with it selected is allowed. */
  const deviceOptions: CardOption[] = [
    { id: null, title: t('inventory.labels.deviceDesignAuto'), description: t('inventory.labels.deviceDesignAutoHint') },
    ...designs.map((design) => asOption(design, null)),
  ];

  const driverReady = driverTemplateId !== null && !driverOptions.find((o) => o.id === driverTemplateId)?.complaint;
  const cellsPerSheet = sheet ? sheet.cols * sheet.rows : null;
  const startPosition = Number(startInput);
  const startValid =
    cellsPerSheet === null ||
    (Number.isInteger(startPosition) && startPosition >= 1 && startPosition <= cellsPerSheet);

  // ── The picture before the print ─────────────────────────────────────
  // One label is shown: the first selected spool, in the order they will print.
  const firstSpool = sortedSpools.find((s) => selectedIds.has(s.id)) ?? null;
  const firstName = firstSpool ? displayNameById.get(firstSpool.id) || firstSpool.material || `#${firstSpool.id}` : '';
  const firstEntry = firstSpool ? { id: firstSpool.id, display_name: displayNameById.get(firstSpool.id) ?? null } : null;
  const previewCaption =
    selectedCount > 1 ? t('inventory.labels.preview.firstOf', { count: selectedCount, name: firstName }) : firstName;
  /** ⚠️ A desk printer's picture is ITS picture: the one-bit raster the bridge
   *  is handed, for the stock that printer reports. With several printers the
   *  first that can take the design is shown, and named. */
  const previewDevice = devices.find((device) => cassetteComplaint(device) === null) ?? null;

  async function sendToDevice(device: LabelDevice) {
    if (noSelection || sending !== null) return;
    const ids = sortedSpools.filter((s) => selectedIds.has(s.id)).map((s) => s.id);
    const spools = ids.map((id) => ({ id, display_name: displayNameById.get(id) ?? null }));
    setSending(device.id);
    try {
      const jobs = await send.mutateAsync({
        device_id: device.id,
        spools,
        ...(deviceTemplateId !== null ? { template_id: deviceTemplateId } : {}),
      });
      showToast(t('inventory.labels.queuedOnDevice', { count: jobs.length }), 'success');
      onClose();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      showToast(msg, 'error');
    } finally {
      setSending(null);
    }
  }

  async function handlePick(templateId: number) {
    if (noSelection || pending) return;
    // ⚠️ Before the await, while this is still the user's click — see claimTab.
    const tab = claimTab();
    // Order matters: the backend (labels.py) prints labels in the same
    // order we send IDs. Use the sorted list so a "by colour" sort
    // flows through to the PDF instead of being clobbered by an
    // ascending-ID re-sort (upstream Bambuddy #1410).
    const ids = sortedSpools.filter((s) => selectedIds.has(s.id)).map((s) => s.id);
    // Forward the user's composed display name per spool — backend uses it
    // verbatim for the label's bold central line, falling back to the
    // backend-side composer when omitted.
    const spools = ids.map((id) => ({
      id,
      display_name: displayNameById.get(id) ?? null,
    }));
    setPending(templateId);
    const body = {
      spools,
      template_id: templateId,
      ...(sheetId !== null ? { sheet_id: sheetId } : {}),
      ...(sheetId !== null && startPosition > 1 ? { starting_position: startPosition } : {}),
      monochrome,
    };
    try {
      const blob = spoolmanMode
        ? await api.printSpoolmanSpoolLabels(body)
        : await api.printSpoolLabels(body);
      showPdfInTab(tab, blob);
      remember({ sheetId, templateId, start: sheetId !== null ? startInput : '1' });
      onClose();
    } catch (err) {
      // The blank tab is ours and now pointless — leaving it is litter the
      // person has to close to find the error message behind it.
      tab?.close();
      const msg = err instanceof Error ? err.message : String(err);
      showToast(
        t('inventory.labels.error', { msg, defaultValue: 'Could not generate labels: {{msg}}' }),
        'error',
      );
    } finally {
      setPending(null);
    }
  }

  /**
   * Save the selected labels as pictures: one PNG, or a ZIP of them.
   *
   * ⚠️ No paper is sent. A sheet is how a PDF is laid out; a picture is one
   * label at the design's own size, whatever it would have been printed on.
   * The dialog stays open — somebody saving pictures for one printer's
   * software may still want the PDF for another.
   */
  async function savePictures(templateId: number) {
    if (noSelection || pending !== null || saving) return;
    const ids = sortedSpools.filter((s) => selectedIds.has(s.id)).map((s) => s.id);
    const spools = ids.map((id) => ({ id, display_name: displayNameById.get(id) ?? null }));
    setSaving(true);
    try {
      const saved = await api.renderSpoolLabelPictures(
        { spools, template_id: templateId, monochrome, dpi: pictureDpi },
        spoolmanMode,
      );
      saveFile(saved.blob, saved.filename ?? (spools.length === 1 ? 'bamdude-label.png' : 'bamdude-labels.zip'));
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      showToast(t('inventory.labels.png.error', { msg }), 'error');
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      onClose={onClose}
      labelledBy={headingId}
      header={
        <>
          <Printer className="w-5 h-5 text-bambu-green" />
          <h2 id={headingId} className="text-lg font-semibold text-white">
            {t('inventory.labels.title')}
          </h2>
          {selectedCount > 0 && (
            <span className="text-sm text-bambu-gray">
              ({t('inventory.labels.selectedCount', { count: selectedCount })})
            </span>
          )}
        </>
      }
      size="3xl"
      bodyClassName="flex flex-col"
    >
      {/* Search + material chips */}
      <div className="p-4 space-y-2 border-b border-bambu-dark-tertiary">
        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-bambu-gray pointer-events-none" />
          <input
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t('inventory.labels.searchPlaceholder')}
            className="w-full pl-9 pr-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm placeholder:text-bambu-gray focus:outline-none focus:border-bambu-green"
          />
        </div>
        {materials.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-xs text-bambu-gray mr-1">
              {t('inventory.labels.filterByMaterial')}
            </span>
            <button
              type="button"
              onClick={() => setMaterialFilter('')}
              className={`px-2 py-0.5 text-xs rounded-full border transition ${
                materialFilter === ''
                  ? 'bg-bambu-green text-white border-bambu-green'
                  : 'bg-bambu-dark text-bambu-gray border-bambu-dark-tertiary hover:border-bambu-gray'
              }`}
            >
              {t('inventory.labels.allMaterials')}
            </button>
            {materials.map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setMaterialFilter(m)}
                className={`px-2 py-0.5 text-xs rounded-full border transition ${
                  materialFilter === m
                    ? 'bg-bambu-green text-white border-bambu-green'
                    : 'bg-bambu-dark text-bambu-gray border-bambu-dark-tertiary hover:border-bambu-gray'
                }`}
              >
                {m}
              </button>
            ))}
          </div>
        )}
        {/* #1410: sort toggle. 'id' default keeps the historical
            ascending-ID order; 'color' clusters by hue (rainbow +
            neutrals trailing). Sort order flows through to the PDF
            via ``handlePick`` so multi-colour rolls group physically
            on the printed sheet. */}
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-bambu-gray mr-1">
            {t('inventory.labels.sortBy.label')}
          </span>
          <button
            type="button"
            onClick={() => setSortMode('id')}
            className={`px-2 py-0.5 text-xs rounded-full border transition ${
              sortMode === 'id'
                ? 'bg-bambu-green text-white border-bambu-green'
                : 'bg-bambu-dark text-bambu-gray border-bambu-dark-tertiary hover:border-bambu-gray'
            }`}
          >
            {t('inventory.labels.sortBy.id')}
          </button>
          <button
            type="button"
            onClick={() => setSortMode('color')}
            className={`px-2 py-0.5 text-xs rounded-full border transition ${
              sortMode === 'color'
                ? 'bg-bambu-green text-white border-bambu-green'
                : 'bg-bambu-dark text-bambu-gray border-bambu-dark-tertiary hover:border-bambu-gray'
            }`}
          >
            {t('inventory.labels.sortBy.color')}
          </button>
        </div>
      </div>

      {/* Action bar */}
      <div className="px-4 pt-3 pb-2 flex items-center justify-between gap-3 flex-wrap">
        <span className="text-sm text-bambu-gray">
          {t('inventory.labels.pickSpools')}
        </span>
        <div className="flex items-center gap-3 text-xs">
          <button
            type="button"
            onClick={allVisibleChecked ? deselectVisible : selectAllVisible}
            disabled={visibleSpools.length === 0}
            className="text-bambu-green hover:underline disabled:opacity-50 disabled:no-underline disabled:cursor-not-allowed"
          >
            {allVisibleChecked
              ? t('inventory.labels.deselectVisible')
              : t('inventory.labels.selectVisible', { count: visibleSpools.length })}
          </button>
          <button
            type="button"
            onClick={clearAll}
            disabled={selectedCount === 0}
            className="text-bambu-gray hover:text-white hover:underline disabled:opacity-50 disabled:no-underline disabled:cursor-not-allowed"
          >
            {t('inventory.labels.clearAll')}
          </button>
        </div>
      </div>

      {/* Spool list — ``min-h-0`` overrides the implicit min-height: auto on
          flex items so the list can yield height, which is what keeps the
          controls below it visible on a tight viewport (upstream #1230 /
          61314cf2).

          ⚠️ Capped as well as flexible. Left to take everything going it ran
          about half the dialog, pushing the paper, the design and Print far
          enough down that the choice you came to make was off-screen. The
          list is the part you scroll; those are the part you act on. */}
      <div className="flex-1 overflow-y-auto px-2 pb-2 min-h-0 max-h-[38vh]">
        {visibleSpools.length === 0 ? (
          <div className="text-center text-sm text-bambu-gray py-4">
            {sortedSpools.length === 0
              ? t('inventory.labels.noSpoolsToShow')
              : t('inventory.labels.noMatches')}
          </div>
        ) : (
          <ul className="space-y-0.5">
            {visibleSpools.map((s) => {
              const checked = selectedIds.has(s.id);
              const displayName = displayNameById.get(s.id) || '';
              return (
                <li key={s.id}>
                  <label className="flex items-center gap-3 px-2 py-1.5 rounded hover:bg-bambu-dark-tertiary/50 cursor-pointer">
                    {checked ? (
                      <SelectionBox checked={true} className="w-4 h-4 shrink-0" />
                    ) : (
                      <SelectionBox checked={false} className="w-4 h-4 shrink-0" />
                    )}
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleOne(s.id)}
                      className="sr-only"
                    />
                    <span
                      className="w-4 h-4 rounded border border-black/20 shrink-0"
                      style={swatchStyle(s.rgba)}
                    />
                    <span className="flex-1 min-w-0 truncate text-sm text-white">
                      {displayName || s.material}
                    </span>
                    <span className="text-xs font-mono text-bambu-gray shrink-0">
                      #{s.id}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Print options (#1870) */}
      <div className="px-4 pt-2 pb-1 border-t border-bambu-dark-tertiary">
        <label className="inline-flex items-center gap-2 cursor-pointer select-none">
          {monochrome ? (
            <SelectionBox checked={true} className="w-4 h-4 shrink-0" />
          ) : (
            <SelectionBox checked={false} className="w-4 h-4 shrink-0" />
          )}
          <input
            type="checkbox"
            checked={monochrome}
            onChange={(e) => setMonochrome(e.target.checked)}
            className="sr-only"
          />
          <span className="text-sm text-white">
            {t('inventory.labels.monochrome', 'Monochrome (black & white printer)')}
          </span>
          <span className="text-xs text-bambu-gray">
            {t('inventory.labels.monochromeHint', 'Drops the colour swatch; the hex line still carries the colour')}
          </span>
        </label>
      </div>

      {/* ── How this batch goes out ──────────────────────────────────
          Asked only when there is something to answer: a desk printer that
          has been adopted and switched on. Otherwise the driver is not a
          choice, it is simply what happens, and a step with one button is a
          click that teaches nothing. */}
      {routeIsAChoice && route === null && (
        <div className="px-3 pt-1 pb-2 space-y-2">
          <div className="text-xs font-medium text-white">{t('inventory.labels.route.title')}</div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <button
              disabled={noSelection}
              onClick={() => setRoute('driver')}
              className="text-left p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-green disabled:opacity-50 flex items-center gap-2"
            >
              <FileText className="w-4 h-4 text-bambu-gray shrink-0" />
              <span className="min-w-0">
                <span className="block font-medium text-white text-sm">{t('inventory.labels.route.driver')}</span>
                <span className="block text-xs text-bambu-gray">{t('inventory.labels.route.driverHint')}</span>
              </span>
            </button>
            <button
              disabled={noSelection}
              onClick={() => setRoute('device')}
              className="text-left p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark hover:border-bambu-green disabled:opacity-50 flex items-center gap-2"
            >
              <Printer className="w-4 h-4 text-bambu-gray shrink-0" />
              <span className="min-w-0">
                <span className="block font-medium text-white text-sm">{t('inventory.labels.route.device')}</span>
                <span className="block text-xs text-bambu-gray">{t('inventory.labels.route.deviceHint')}</span>
              </span>
            </button>
          </div>
        </div>
      )}

      {effectiveRoute !== null && (
        <div className="px-3 pt-1 pb-2 space-y-2">
          {routeIsAChoice && (
            <button
              onClick={() => setRoute(null)}
              disabled={pending !== null || sending !== null}
              className="text-xs text-bambu-gray hover:text-white disabled:opacity-50"
            >
              ← {t('inventory.labels.route.back')}
            </button>
          )}

          {/* ⚠️ **Paper first, design second, print last — and print is its
              own button.** The design used to be a grid where clicking a card
              printed immediately, which read well with six of them and stops
              reading at all once somebody has drawn a dozen: the list grows
              downward forever and the choice is destroyed by the same click
              that acts on it. Two dropdowns and a button say what will happen
              before it happens, and stay the same size. */}
          {effectiveRoute === 'driver' && (sheets ?? []).length > 0 && (
            <CardSelect
              label={t('inventory.labels.sheet.label')}
              options={paperOptions}
              value={sheetId}
              onChange={(id) => {
                setSheetId(id);
                setStartInput('1');
              }}
              disabled={pending !== null}
            />
          )}

          {/* The usual reason a sheet drifts off its stickers, and it looks just
              like a wrong geometry — so it is said where the sheet is chosen. */}
          {effectiveRoute === 'driver' && sheet !== null && (
            <p className="text-xs text-bambu-gray">{t('inventory.labels.sheet.scaleHint')}</p>
          )}

          {/* A half-used sheet: where the first label goes. Only a sheet has cells. */}
          {effectiveRoute === 'driver' && cellsPerSheet !== null && (
            <div className="flex items-center gap-3">
              <label htmlFor="label-starting-position" className="text-sm text-white whitespace-nowrap">
                {t('inventory.labels.startingPosition')}
              </label>
              <input
                id="label-starting-position"
                type="number"
                min={1}
                max={cellsPerSheet}
                step={1}
                value={startInput}
                onChange={(event) => setStartInput(event.target.value)}
                disabled={pending !== null}
                aria-invalid={!startValid}
                aria-describedby="label-starting-position-hint"
                className={`w-20 px-2 py-1 bg-bambu-dark border rounded text-white text-sm focus:outline-none ${
                  startValid ? 'border-bambu-dark-tertiary focus:border-bambu-green' : 'border-red-500'
                }`}
              />
              <span
                id="label-starting-position-hint"
                className={`text-xs ${startValid ? 'text-bambu-gray' : 'text-red-400'}`}
              >
                {t('inventory.labels.startingPositionHint', { max: cellsPerSheet })}
              </span>
            </div>
          )}

          {designs.length === 0 ? (
            <p className="text-sm text-bambu-gray p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark">
              {t('inventory.labels.noDesigns')}
            </p>
          ) : (
            effectiveRoute === 'driver' && (
              <>
                <CardSelect
                  label={t('inventory.labels.design')}
                  options={driverOptions}
                  value={driverTemplateId}
                  onChange={setDriverTemplateId}
                  disabled={pending !== null}
                />
                {driverTemplateId !== null && driverReady && firstEntry !== null && (
                  <LabelPicturePreview
                    requestKey={[spoolmanMode, driverTemplateId, firstEntry.id, firstEntry.display_name, monochrome].join('|')}
                    load={(signal) =>
                      api.renderSpoolLabelPictures(
                        { spools: [firstEntry], template_id: driverTemplateId, monochrome, dpi: PREVIEW_DPI },
                        spoolmanMode,
                        signal,
                      )
                    }
                    name={firstName}
                    caption={previewCaption}
                  />
                )}
                <Button
                  className="w-full"
                  disabled={noSelection || pending !== null || !driverReady || !startValid}
                  onClick={() => driverTemplateId !== null && handlePick(driverTemplateId)}
                >
                  {pending !== null && <Loader2 className="w-4 h-4 animate-spin" />}
                  {t('common.print')}
                </Button>

                {/* The same labels for a program that takes pictures. Beside
                    Print, not instead of it: most people want the PDF. */}
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    variant="secondary"
                    disabled={noSelection || pending !== null || saving || !driverReady}
                    onClick={() => driverTemplateId !== null && savePictures(driverTemplateId)}
                  >
                    {saving ? <Loader2 className="w-4 h-4 animate-spin" /> : <Download className="w-4 h-4" />}
                    {t('inventory.labels.png.save')}
                  </Button>
                  <Select
                    aria-label={t('inventory.labels.png.resolution')}
                    value={pictureDpi}
                    onChange={(event) => setPictureDpi(Number(event.target.value) as LabelPictureDpi)}
                    disabled={saving}
                  >
                    {PICTURE_DPIS.map((dpi) => (
                      <option key={dpi} value={dpi}>
                        {t('inventory.labels.png.dpi', { dpi })}
                      </option>
                    ))}
                  </Select>
                  <span className="text-xs text-bambu-gray flex-1 min-w-48">{t('inventory.labels.png.hint')}</span>
                </div>
              </>
            )
          )}

          {/* Choose the design, then press a printer — the printer button is
              what prints, because there is nothing to open and decide about.
              ⚠️ No design GRID here at all: every card in one renders a PDF,
              which is a download nobody wants for a printer on the desk. */}
          {effectiveRoute === 'device' && designs.length > 0 && (
            <div className="p-2.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark space-y-2">
              <div className="text-xs font-medium text-white">{t('inventory.labels.sendToDevice')}</div>

              <CardSelect
                label={t('inventory.labels.design')}
                options={deviceOptions}
                value={deviceTemplateId}
                onChange={setDeviceTemplateId}
                disabled={sending !== null}
              />

              {previewDevice !== null && firstEntry !== null && (
                <LabelPicturePreview
                  requestKey={['device', previewDevice.id, deviceTemplateId, firstEntry.id, firstEntry.display_name].join('|')}
                  load={async (signal) => ({
                    blob: await api.previewDeviceLabel(
                      {
                        device_id: previewDevice.id,
                        spool: firstEntry,
                        ...(deviceTemplateId !== null ? { template_id: deviceTemplateId } : {}),
                      },
                      signal,
                    ),
                    warnings: [],
                  })}
                  name={firstName}
                  caption={
                    devices.length > 1
                      ? t('inventory.labels.preview.onDevice', {
                          device: previewDevice.name || previewDevice.model || previewDevice.installation_id,
                          name: firstName,
                        })
                      : previewCaption
                  }
                />
              )}

              {devices.map((device) => {
                const complaint = cassetteComplaint(device);
                return (
                  <button
                    key={device.id}
                    disabled={noSelection || sending !== null || complaint !== null}
                    onClick={() => sendToDevice(device)}
                    data-hint={complaint ?? undefined}
                    className="w-full text-left p-2 rounded-lg border border-bambu-dark-tertiary hover:border-bambu-green disabled:opacity-50 disabled:hover:border-bambu-dark-tertiary flex items-center gap-2"
                  >
                    <Printer className="w-4 h-4 text-bambu-gray shrink-0" />
                    <div className="flex-1 min-w-0">
                      <div className="text-sm text-white truncate">
                        {device.name || device.model || device.installation_id}
                      </div>
                      {/* ⚠️ The complaint REPLACES the cassette line rather
                          than joining it: what is loaded is exactly what the
                          complaint is about, and saying it twice in different
                          words reads as two problems. */}
                      <div
                        className={`text-xs truncate ${
                          complaint ? 'text-amber-600 dark:text-amber-400' : 'text-bambu-gray'
                        }`}
                      >
                        {complaint ??
                          (device.network
                            ? t('inventory.labels.deviceMedia', { media: labelMediaName(device.media, t) })
                            : device.cassette_width_mm && device.cassette_height_mm
                              ? t('inventory.labels.deviceCassette', {
                                  width: device.cassette_width_mm,
                                  height: device.cassette_height_mm,
                                })
                              : t('inventory.labels.deviceCassetteUnknown'))}
                        {/* A network printer is asked when a label goes out; until then
                            nothing says it is offline. */}
                        {!complaint && !device.network && !device.printer_reachable &&
                          ` – ${t('inventory.labels.deviceOffline')}`}
                      </div>
                    </div>
                    {sending === device.id && (
                      <Loader2 className="w-4 h-4 animate-spin text-bambu-green shrink-0" />
                    )}
                  </button>
                );
              })}
            </div>
          )}
        </div>
      )}

      <div className="flex justify-end gap-2 px-4 py-2 border-t border-bambu-dark-tertiary">
        <Button variant="secondary" onClick={onClose} disabled={pending !== null}>
          {t('common.cancel')}
        </Button>
      </div>
    </Modal>
  );
}
