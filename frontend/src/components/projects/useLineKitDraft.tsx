import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../api/client';
import type {
  LineConfigurationBody,
  LineConfigurationImpact,
  LineSavedPart,
  Product,
  ProductPart,
  ProjectLine,
} from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { useProductDetail } from '../../hooks/useProductDetail';
import { canReadProducts } from '../../utils/workshopRights';
import { Button } from '../Button';
import { bindingByGroup, type BindingGroup } from '../products/partBinding';
import { saveAllowed } from './lineConfigSave';
import {
  COMBINATION_STATE_KEY,
  choicesKey,
  isCombinationRefusal,
  reasonsText,
  useCombinationState,
} from './useCombinationState';

/**
 * The configuration of an order line being edited — what the former «Part configuration»
 * dialog held (spec workshop-product-variants, rules 11–14, 26; WS-13 E5 F), moved out
 * WITHOUT changing a rule so that «Edit line» carries it (spec order-line-edit-one-dialog):
 * the option of each group, and per part whether it is in the kit and how many per unit —
 * or, for a parts line, how many of each.
 *
 * Every change is previewed by the server's dry run before anything is saved: which parts
 * drop out, what of them is already printed or queued (it becomes surplus), and what the
 * line's reservation becomes. The figures are the server's; the section only says them.
 *
 * ⚠️ «Reset to standard» is the FULL reset — the standard options AND no changed count
 * (E5 R03), the counts the line was saved with and the parts added to it by hand among them. A
 * group without a standard option stays unchosen through it (R11). What it puts back is not
 * typed: it follows the option chosen next, as an untouched count does.
 *
 * Whether the chosen combination can be ordered is the server's answer
 * (`useCombinationState`, spec product-part-variant-combinations п. 25): a value that would
 * close it is marked and stays clickable — two groups can be changed one after the other to
 * leave a closed choice; a value no available combination holds is off, unless the line has
 * it or it is chosen. Save waits for that answer and refuses a closed choice — whose dry run
 * is not asked, the server would refuse it as well — but only when the CHOICES differ from
 * the line's own: a saved line whose combination closed later keeps it, and its counts can
 * still be changed (the server checks only a changed choice).
 *
 * The draft follows the line it is given: the dialog passes the line as the order holds it
 * NOW (WS-13 E4 final review M2), and `expected_revision` refuses a write over a newer one.
 */

export type EditablePart = Pick<
  ProductPart,
  'id' | 'kind' | 'name' | 'qty_per_unit' | 'variant_option_ids' | 'variant_option_counts' | 'image'
> & {
  key: string;
  catalogIdentity?: string | null;
  document?: LineSavedPart;
  archived: boolean;
};

export function isConfigurationStale(error: unknown): boolean {
  return error instanceof ApiError && error.code === 'line_configuration_stale';
}

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

function byOrder(a: ProductPart, b: ProductPart): number {
  return (a.sort_order ?? 0) - (b.sort_order ?? 0) || a.id - b.id;
}

/** Every group's standard option — a group without one is left out, as the server leaves it (E5 R11). */
function defaultsOf(product: Product | undefined): Record<number, number> {
  const out: Record<number, number> = {};
  for (const group of product?.variant_groups ?? []) {
    if (group.default_option_id != null) out[group.id] = group.default_option_id;
  }
  return out;
}

/** How many of a part a kit with these options has when the part is in it: the chosen option's own
 *  count, else the general one — a general 0 is «out of the kit» whatever the options say. The
 *  server's `line_composition.standard_per`. */
export function standardUnder(
  part: Pick<ProductPart, 'variant_option_counts' | 'qty_per_unit'>,
  chosen: ReadonlySet<number>,
): number {
  if (part.qty_per_unit === 0) return 0;
  const own = Object.entries(part.variant_option_counts ?? {}).find(([optionId]) => chosen.has(Number(optionId)));
  return own ? own[1] : part.qty_per_unit;
}

/** A part's count per unit under the chosen options, before the line's own changes: in the kit when,
 *  in every group it is bound in, the chosen option is one of its options («and» across groups, «or»
 *  within one); a part bound to nothing is always in. An option the product's groups do not hold
 *  is a group nobody can choose in — never «always in the kit». */
export function basePer(
  part: Pick<ProductPart, 'variant_option_ids' | 'variant_option_counts' | 'qty_per_unit'>,
  chosen: ReadonlySet<number>,
  groups: readonly BindingGroup[],
): number {
  const known = new Set(groups.flatMap((group) => group.options.map((option) => option.id)));
  if (part.variant_option_ids.some((id) => !known.has(id))) return 0;
  for (const optionIds of bindingByGroup(groups, part.variant_option_ids).values()) {
    if (!optionIds.some((id) => chosen.has(id))) return 0;
  }
  return standardUnder(part, chosen);
}

/**
 * The body the server gets: every group's choice, and only the counts that
 * differ from what the chosen options give anyway (a parts line: every wanted
 * count). The server keeps the same rule; saying it here keeps the dirty check
 * and the preview honest.
 */
function bodyOf(
  product: Product | undefined,
  isParts: boolean,
  choices: Record<number, number>,
  counts: Record<number, number>,
): LineConfigurationBody {
  if (isParts) {
    return {
      choices: {},
      part_counts: Object.fromEntries(Object.entries(counts).filter(([, qty]) => qty > 0)),
    };
  }
  const chosen = { ...defaultsOf(product), ...choices };
  const set = new Set(Object.values(chosen));
  const parts = new Map((product?.parts ?? []).map((p) => [p.id, p]));
  const changed: Record<number, number> = {};
  for (const [pid, qty] of Object.entries(counts)) {
    const part = parts.get(Number(pid));
    if (part && qty !== basePer(part, set, product?.variant_groups ?? [])) changed[Number(pid)] = qty;
  }
  return { choices: chosen, part_counts: changed };
}

export function useLineKitDraft({ orderId, line }: { orderId: number; line: ProjectLine }) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const { hasPermission } = useAuth();
  const markId = useId();
  const productQuery = useProductDetail(line.product_id);
  const product = productQuery.data;
  const isParts = line.mode === 'parts';
  const sources = useQuery({
    queryKey: ['product-part-sources', line.product_id],
    queryFn: () => api.getProductSources(line.product_id),
  });
  const sourcesOf = useMemo(
    () => new Map((sources.data?.parts ?? []).map((p) => [p.part_id, p.sources])),
    [sources.data],
  );

  const initialChoices = useMemo<Record<number, number>>(
    () => Object.fromEntries((line.configuration?.choices ?? []).map((c) => [c.group_id, c.option_id])),
    [line],
  );
  const initialCounts = useMemo<Record<number, number>>(
    () => Object.fromEntries((line.configuration?.changed_parts ?? []).map((p) => [p.part_id, p.qty])),
    [line],
  );
  const [choiceEdits, setChoiceEdits] = useState<Record<number, number | null>>({});
  const choices = { ...initialChoices };
  for (const [groupId, optionId] of Object.entries(choiceEdits)) {
    if (optionId == null) delete choices[Number(groupId)];
    else choices[Number(groupId)] = optionId;
  }
  const [counts, setCounts] = useState<Record<number, number>>(initialCounts);
  // «Edit line» stays open while the order is read again (WS-13 E4 final review M2): counts not
  // touched yet follow the line as the order holds it now, not the one the dialog opened on.
  const [countsSeed, setCountsSeed] = useState(initialCounts);
  if (countsSeed !== initialCounts) {
    setCountsSeed(initialCounts);
    if (counts === countsSeed) setCounts(initialCounts);
  }
  const [resetCounts, setResetCounts] = useState(false);
  const [editedCounts, setEditedCounts] = useState<Record<string, number>>({});
  const savedStandards = new Map((line.configuration?.changed_parts ?? []).map((row) => [row.part_id, row.standard_qty]));

  const revision = line.configuration?.revision;
  const saved = new Map([
    ...line.parts.filter((p) => p.qty_per_unit > 0).map((p) => [p.part_id, p.qty_per_unit] as const),
    ...(line.purchased ?? []).filter((p) => p.per > 0).map((p) => [p.part_id, p.per] as const),
  ]);
  const [confirmed, setConfirmed] = useState<{ body: string; revision: number; version: string } | null>(null);
  const defaults = defaultsOf(product);
  const groups = product?.variant_groups ?? [];
  // The combination as the server reads it — every group's choice; the line's own beside it.
  const chosen = { ...defaults, ...choices };
  const choicesChanged = !isParts && choicesKey(chosen) !== choicesKey({ ...defaults, ...initialChoices });
  const editingSaved = revision != null && !choicesChanged;
  const chosenSet = new Set(Object.values(chosen));
  const catalog = [...(product?.parts ?? [])].filter((part) => !part.ignored).sort(byOrder);
  const byId = new Map(catalog.map((part) => [part.id, part]));
  const documentRows = line.configuration?.saved_parts;
  const countIdentities = line.configuration?.count_identities;
  // A part taken out of this line: its document has no row of it, only the count 0.
  const takenOut = (part: ProductPart) => part.composition_identity != null
    && countIdentities?.[part.id] === part.composition_identity && initialCounts[part.id] === 0;
  const documentById = new Map(documentRows?.map((row) => [row.part_id, row]));
  const isLive = (row: LineSavedPart) => row.in_catalog && byId.get(row.part_id)?.composition_identity === row.identity;
  const parts: EditablePart[] = catalog.flatMap((part) => {
    const row = documentById.get(part.id);
    const document = row && isLive(row) ? row : undefined;
    const isSaved = documentRows ? document != null : saved.has(part.id);
    if (editingSaved && !isSaved && !takenOut(part)) return [];
    return [{
      ...part, name: document?.name ?? part.name, document, catalogIdentity: part.composition_identity,
      key: document?.identity ?? part.composition_identity ?? String(part.id), archived: false,
    }];
  });
  for (const row of documentRows ?? []) {
    if (isLive(row)) continue;
    parts.push({
      id: row.part_id, name: row.name, kind: row.kind, key: row.identity, archived: true,
      qty_per_unit: row.qty, variant_option_ids: [], variant_option_counts: {}, document: row,
    });
  }

  // A zero override still belongs to the catalog identity that the order excluded.
  const liveCounts = (values: Record<number, number>) => countIdentities
    ? Object.fromEntries(Object.entries(values).filter(([id]) => {
        const part = byId.get(Number(id));
        return part?.composition_identity != null && part.composition_identity === countIdentities[Number(id)];
      }))
    : values;
  const inheritedCounts = liveCounts(revision == null ? counts : resetCounts ? {} : initialCounts);
  const body: LineConfigurationBody = editingSaved
    ? { choices: {}, part_counts: {} }
    : bodyOf(product, isParts, choices, inheritedCounts);

  /** The row before a person touches it: `base` – what the kit gives, `standard` – what the product
   *  gives today for the options without the line's own counts, `qty` – with the count the line keeps.
   *  Of an archived part only the document says what the standard was. */
  const untouched = (part: EditablePart) => {
    if (editingSaved) {
      const base = part.document?.qty ?? saved.get(part.id) ?? 0;
      if (isParts) return { base, standard: base, qty: base };
      const standard = part.archived ? savedStandards.get(part.id) ?? base : basePer(part, chosenSet, groups);
      return { base, standard, qty: resetCounts ? standard : base };
    }
    const base = isParts || part.archived ? 0 : basePer(part, chosenSet, groups);
    const manual = part.document?.manual && !resetCounts ? part.document.qty : undefined;
    return { base, standard: base, qty: (part.archived ? undefined : inheritedCounts[part.id]) ?? manual ?? base };
  };
  const shownOf = (part: EditablePart) => editedCounts[part.key] ?? untouched(part).qty;
  /** A count the chosen options would not give — typed now or saved with the line (E5-F06). */
  const isChanged = (part: EditablePart) => !isParts && shownOf(part) !== untouched(part).standard;
  const savedEdits: Record<string, number> = {};
  const numericEdits: Record<number, number> = {};
  const catalogEdits: Record<string, number> = {};
  let removesArchived = false;
  if (revision != null) {
    for (const part of parts) {
      // What a reset puts back is said to the server where it would keep the line's own count:
      // any count while the options stay, a part added by hand whatever they are.
      const keeps = editingSaved ? untouched(part).base : part.document?.manual ? part.document.qty : null;
      const qty = editedCounts[part.key] ?? (resetCounts && keeps != null ? untouched(part).qty : null);
      if (qty == null || (qty === keeps && (editingSaved || editedCounts[part.key] == null))) continue;
      if (part.document) {
        savedEdits[part.document.identity] = qty;
        removesArchived ||= part.archived && qty === 0;
      } else if (part.catalogIdentity) {
        catalogEdits[part.catalogIdentity] = qty;
      } else if (editingSaved) {
        numericEdits[part.id] = qty;
      } else {
        body.part_counts[part.id] = qty;
        continue;
      }
      if (!part.archived) delete body.part_counts[part.id];
    }
    for (const [id, qty] of Object.entries(body.part_counts)) {
      const identity = byId.get(Number(id))?.composition_identity;
      if (!identity) continue;
      catalogEdits[identity] = qty;
      delete body.part_counts[Number(id)];
    }
  }
  if (Object.keys(savedEdits).length) body.saved_part_edits = savedEdits;
  if (Object.keys(numericEdits).length) body.part_edits = numericEdits;
  if (Object.keys(catalogEdits).length) body.catalog_part_edits = catalogEdits;
  const reviewRequired = revision != null && (choicesChanged || removesArchived);
  const bodyKey = JSON.stringify(body);
  const initialKey = editingSaved
    ? JSON.stringify({ choices: {}, part_counts: {} })
    : JSON.stringify(bodyOf(product, isParts, initialChoices, liveCounts(initialCounts)));
  const dirty = product != null && bodyKey !== initialKey;
  const debouncedKey = useDebouncedValue(bodyKey, 300);
  const settled = debouncedKey === bodyKey;
  const combination = useCombinationState(
    line.product_id,
    chosen,
    !isParts && product != null && groups.length > 0 && canReadProducts(hasPermission),
  );
  // Only a changed choice is the server's to refuse; while its answer is not in, nothing is sent.
  const combinationBlocks = choicesChanged && combination.gate !== 'open';
  // A closed choice is said by the combination note; its dry run would only be refused.
  const combinationClosed = choicesChanged && combination.gate === 'closed';

  const [previewGeneration, setPreviewGeneration] = useState(0);
  const lastStaleDraft = useRef<string | null>(null);
  const refresh = useMutation({
    mutationFn: async () => {
      await Promise.all([
        productQuery.refetch({ throwOnError: true }),
        queryClient.refetchQueries({ queryKey: ['project', orderId], exact: true, type: 'active' }, { throwOnError: true }),
        queryClient.invalidateQueries({ queryKey: [COMBINATION_STATE_KEY, line.product_id] }),
      ]);
    },
    onMutate: () => setConfirmed(null),
    onSuccess: () => setPreviewGeneration((generation) => generation + 1),
  });
  const refreshing = refresh.isPending || refresh.isError;
  const refreshDraft = () => refresh.mutate();

  // Refetch the inputs before asking about this draft again. A failed refresh
  // leaves Save disabled and offers a retry instead of reusing the old proposal.
  const preview = useQuery<LineConfigurationImpact>({
    queryKey: ['line-config-preview', orderId, line.id, revision, previewGeneration, debouncedKey],
    queryFn: async () => {
      const draft = JSON.parse(debouncedKey) as LineConfigurationBody;
      const draftKey = JSON.stringify([revision, draft]);
      try {
        const impact = await api.previewLineConfiguration(orderId, line.id, { ...draft, expected_revision: revision ?? undefined });
        if (lastStaleDraft.current === draftKey) lastStaleDraft.current = null;
        return impact;
      } catch (error) {
        if (isConfigurationStale(error) && lastStaleDraft.current !== draftKey) {
          lastStaleDraft.current = draftKey;
          refreshDraft();
        }
        throw error;
      }
    },
    enabled: product != null && debouncedKey !== initialKey && settled && !combinationBlocks && !refreshing,
    retry: false,
    staleTime: 30_000,
  });

  const reviewVersion = preview.data?.review_version;
  const reviewConfirmed = confirmed != null && confirmed.body === bodyKey
    && confirmed.revision === revision && confirmed.version === reviewVersion;
  const save = useMutation({
    mutationFn: (request: LineConfigurationBody) => api.setLineConfiguration(orderId, line.id, request),
    // The combination closed since it was read: read it again, so the marks and reasons say so.
    onError: (err) => {
      if (isConfigurationStale(err)) {
        refreshDraft();
      } else if (isCombinationRefusal(err)) {
        void queryClient.invalidateQueries({ queryKey: [COMBINATION_STATE_KEY, line.product_id] });
      }
    },
  });

  const setCount = (part: EditablePart, qty: number) => {
    if (revision != null) {
      // A count put back is no edit: kept, it would stay when the next option has another one.
      const back = qty === untouched(part).qty;
      setEditedCounts((prev) => {
        const next = { ...prev };
        if (back) delete next[part.key];
        else next[part.key] = qty;
        return next;
      });
      return;
    }
    setCounts((prev) => {
      const next = { ...prev };
      if (!isParts && qty === basePer(part, chosenSet, groups)) delete next[part.id];
      else next[part.id] = qty;
      return next;
    });
  };

  const choose = (groupId: number, optionId: number | null) =>
    setChoiceEdits((prev) => ({ ...prev, [groupId]: optionId }));

  const reset = () => {
    setChoiceEdits(Object.fromEntries(groups.map((group) => [group.id, group.default_option_id ?? null])));
    setCounts({});
    setResetCounts(true);
    setEditedCounts({});
  };

  const nonStandardOptions = (product?.variant_groups ?? []).some(
    (g) => (choices[g.id] ?? g.default_option_id ?? null) !== (g.default_option_id ?? null),
  );
  // A draft key the options have since caught up with is no override (review M2).
  const overrides = parts.filter(isChanged).length;
  const canSave =
    saveAllowed({
      productRead: product != null,
      dirty,
      settled,
      fetching: preview.isFetching,
      status: preview.status,
    }) && !refreshing && !combinationBlocks && (!reviewRequired || reviewConfirmed);
  const pending = save.isPending;

  // Beside Save: why it waits or refuses — or that the line keeps a combination closed since.
  // Save names it as its description (`aria-describedby`), so the reason is read with the button.
  const noteId = `${markId}-note`;
  const combinationNote =
    combination.gate === 'closed' ? (
      <span id={noteId} data-testid="combination-note" className="text-amber-700 dark:text-amber-400">
        {t(choicesChanged ? 'orders.combination.closed' : 'orders.combination.closedKept', {
          reasons: reasonsText(t, combination.reasons),
        })}
      </span>
    ) : combination.gate === 'checking' && choicesChanged ? (
      <span id={noteId} data-testid="combination-note">
        {t('orders.combination.checking')}
      </span>
    ) : combination.isError && choicesChanged ? (
      <span data-testid="combination-note" className="inline-flex flex-wrap items-center gap-2">
        <span id={noteId} className="text-amber-700 dark:text-amber-400">
          {t('orders.combination.failed')}
        </span>
        <Button size="sm" variant="ghost" onClick={() => combination.refetch()}>
          {t('common.retry')}
        </Button>
      </span>
    ) : undefined;

  const error: ReactNode | undefined = refresh.isError ? (
    <>
      {refresh.error.message}
      <Button size="sm" variant="ghost" onClick={refreshDraft}>{t('common.retry')}</Button>
    </>
  ) : save.isError && !isConfigurationStale(save.error) ? (
    <>
      {save.error.message}
      {isCombinationRefusal(save.error) && save.error.reasons && (
        <span className="block">{reasonsText(t, save.error.reasons)}</span>
      )}
    </>
  ) : undefined;

  /** Send the draft — the same request the configuration dialog sent; throws its refusal. */
  const submit = async () => {
    await save.mutateAsync({
      ...body,
      expected_revision: revision ?? undefined,
      review_version: reviewConfirmed && confirmed ? confirmed.version : undefined,
    });
  };

  return {
    line,
    product,
    productQuery,
    isParts,
    groups,
    choices,
    initialChoices,
    choose,
    parts,
    chosenSet,
    untouched,
    shownOf,
    isChanged,
    setCount,
    reset,
    overrides,
    nonStandardOptions,
    sourcesOf,
    sources,
    combination,
    combinationClosed,
    markId,
    noteId,
    note: combinationNote,
    preview,
    settled,
    refresh,
    refreshing,
    refreshDraft,
    reviewRequired,
    reviewVersion,
    reviewConfirmed,
    revision,
    bodyKey,
    setConfirmed,
    choicesChanged,
    dirty,
    canSave,
    pending,
    error,
    submit,
  };
}

export type LineKitDraft = ReturnType<typeof useLineKitDraft>;
