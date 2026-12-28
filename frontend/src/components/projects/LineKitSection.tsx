import { useTranslation } from 'react-i18next';
import type { UseQueryResult } from '@tanstack/react-query';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { LineConfigurationImpact, PartImageRef, PartSource, ProductPart } from '../../api/client';
import { Button } from '../Button';
import { RefreshFailedNote } from '../workshop/RefreshFailedNote';
import { WorkshopTableScroll } from '../workshop/WorkshopPanel';
import { MODEL_CHIP, VARIANT_CHIP } from './chips';
import { LivePartThumb } from '../PartThumb';
import { bindingLabel } from '../products/partBinding';
import { CountInput } from './add-to-order/CountInput';
import { basePer, isConfigurationStale, standardUnder, type LineKitDraft } from './useLineKitDraft';
import { isCombinationRefusal, optionLabel, optionState, reasonsText } from './useCombinationState';

const HEAD = 'px-3 py-2 text-left text-xs font-normal text-bambu-gray whitespace-nowrap';
const CELL = 'px-3 py-2 align-top';
/** The server's cap on one part's count (`line_config.MAX_COUNT`). */
const MAX_COUNT = 9999;
/** At most this many sources per part in the «Source» cell (the mockup shows two). */
const SOURCES_SHOWN = 2;

/**
 * The configuration part of «Edit line» (spec order-line-edit-one-dialog): the option of each
 * group, the kit's parts behind a toggle (always shown for a parts line, whose kit IS the line),
 * the dry run's impact and the review confirmation. The draft and its rules are
 * `useLineKitDraft`'s; this only shows them.
 *
 * `disabledReason` makes the whole part read-only and says why: the order or the stock does not
 * allow a configuration change (`configBlockedReason`), or the line's quantity or stock is being
 * changed — the dry run counts from the SAVED quantity and reservation, so the two are saved one
 * after the other.
 */
export function LineKitSection({
  kit,
  disabledReason,
  open,
  onToggle,
}: {
  kit: LineKitDraft;
  disabledReason: string | null;
  open: boolean;
  onToggle: () => void;
}) {
  const { t } = useTranslation();
  const {
    line, product, productQuery, isParts, groups, choices, initialChoices, choose, parts, editingSaved, saved,
    savedStandards, chosenSet, inheritedCounts, editedCounts, body, savedEdits, catalogEdits, setCount, reset,
    overrides, nonStandardOptions, sourcesOf, sources, combination, combinationClosed, markId, preview, settled,
    refresh, refreshing, refreshDraft, reviewRequired, reviewVersion, reviewConfirmed, revision, bodyKey,
    setConfirmed, choicesChanged, dirty, pending,
  } = kit;
  // The variants and the kit are read-only while locked; the kit's toggle stays outside the
  // fieldsets so a locked line's kit can still be looked at (spec order-line-edit-one-dialog).
  const locked = pending || disabledReason != null;

  return productQuery.isPending ? (
      <p className="py-6 text-center text-sm text-bambu-gray">{t('common.loading')}</p>
    ) : productQuery.isError && !product ? (
      <div className="space-y-1 py-4 text-sm">
        <p className="text-amber-700 dark:text-amber-400">{t('orders.lineConfig.productFailed')}</p>
        <p className="text-bambu-gray">{productQuery.error.message}</p>
        <Button size="sm" variant="ghost" onClick={() => productQuery.refetch()}>
          {t('common.retry')}
        </Button>
      </div>
    ) : product ? (
      <div className="space-y-3">
        {disabledReason && (
          <p className="text-xs text-bambu-gray" data-testid="line-kit-locked">
            {disabledReason}
          </p>
        )}
        {productQuery.isError && !refresh.isError && <RefreshFailedNote onRetry={() => productQuery.refetch()} />}
        {(refresh.isPending || refresh.isSuccess) && (
          <p role="status" className="text-sm text-bambu-gray">
            {t(refresh.isPending ? 'orders.lineConfig.checking' : 'orders.lineConfig.refreshed')}
          </p>
        )}

        <fieldset disabled={locked} className="m-0 min-w-0 space-y-3 border-0 p-0">
        {!isParts && product.variant_groups.length > 0 && (
          <p className="text-sm text-bambu-gray-light">{t('orders.lineEdit.variants')}</p>
        )}
        {!isParts &&
          product.variant_groups.length > 0 &&
            product.variant_groups.map((group) => {
              const current = choices[group.id] ?? group.default_option_id ?? null;
              return (
                <fieldset
                  key={group.id}
                  className="m-0 flex flex-wrap items-center gap-4 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 py-2.5"
                >
                  <legend className="float-left mr-2 p-0 text-sm font-semibold text-white">{group.name}</legend>
                  {group.default_option_id == null && (
                    <label className="inline-flex items-center gap-1.5 text-sm text-white">
                      <input
                        type="radio"
                        name={`cfg-group-${group.id}`}
                        checked={current == null}
                        onChange={() => choose(group.id, null)}
                        className="accent-bambu-green"
                      />
                      {t('orders.lineConfig.noChoice')}
                    </label>
                  )}
                  {group.options.map((option) => {
                    // What the line has, and what is chosen, always shows — marked, never off.
                    const { mark, disabled: off } = optionState(combination, option.id, [
                      current,
                      initialChoices[group.id],
                    ]);
                    return (
                      <label
                        key={option.id}
                        data-hint={mark ? t(`orders.combination.option.${mark}`) : undefined}
                        className={`inline-flex items-center gap-1.5 text-sm ${mark ? 'text-amber-700 dark:text-amber-400' : 'text-white'} ${off ? 'cursor-not-allowed opacity-50' : ''}`}
                      >
                        <input
                          type="radio"
                          name={`cfg-group-${group.id}`}
                          checked={current === option.id}
                          disabled={off}
                          aria-describedby={mark ? `${markId}-${mark}` : undefined}
                          onChange={() => choose(group.id, option.id)}
                          className="accent-bambu-green"
                        />
                        {optionLabel(t, option.name, mark)}
                        {option.id === group.default_option_id && (
                          <span className="text-xs text-bambu-gray">{t('orders.lineConfig.standardOption')}</span>
                        )}
                      </label>
                    );
                  })}
                </fieldset>
              );
            })}
        {/* The two descriptions a marked value points at (`aria-describedby`). */}
        {!isParts && product.variant_groups.length > 0 && (
          <>
            <span id={`${markId}-closes`} className="sr-only">
              {t('orders.combination.option.closes')}
            </span>
            <span id={`${markId}-never`} className="sr-only">
              {t('orders.combination.option.never')}
            </span>
          </>
        )}
        </fieldset>

        {!isParts && parts.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-xs text-bambu-gray">
            <Button size="sm" variant="ghost" aria-expanded={open} onClick={onToggle}>
              {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
              {t('orders.lineEdit.kit', { count: parts.length })}
            </Button>
            <span>
              {overrides > 0
                ? t('orders.lineConfig.hint.changed', { count: overrides })
                : nonStandardOptions
                  ? t('orders.lineConfig.hint.chosen')
                  : t('orders.lineConfig.hint.standard')}
            </span>
            {(overrides > 0 || nonStandardOptions) && (
              <Button size="sm" variant="ghost" data-hint={t('orders.lineConfig.resetTitle')} onClick={reset} disabled={locked}>
                {t('orders.lineConfig.reset')}
              </Button>
            )}
          </div>
        )}

        <fieldset disabled={locked} className="m-0 min-w-0 space-y-3 border-0 p-0">
        {parts.length === 0 ? (
          <p className="text-sm text-bambu-gray">{t('orders.lineConfig.noParts')}</p>
        ) : !open && !isParts ? null : (
          <div className="rounded-lg border border-bambu-dark-tertiary">
            <WorkshopTableScroll label={t('orders.lineEdit.kit', { count: parts.length })}>
              <table className="w-full text-sm">
                <thead>
                  <tr>
                    {!isParts && <th className={HEAD}>{t('orders.lineConfig.head.inKit')}</th>}
                    <th className={HEAD}>{t('orders.lineConfig.head.part')}</th>
                    <th className={HEAD}>
                      {t(isParts ? 'orders.lineConfig.head.needed' : 'orders.lineConfig.head.perUnit')}
                    </th>
                    {!isParts && (
                      <th className={HEAD}>{t('orders.lineConfig.head.total', { qty: line.quantity })}</th>
                    )}
                    <th className={HEAD}>{t('orders.lineConfig.head.source')}</th>
                  </tr>
                </thead>
                <tbody>
                  {parts.map((part) => {
                    const base = editingSaved
                      ? (part.document?.qty ?? saved.get(part.id) ?? 0)
                      : isParts || part.archived ? 0 : basePer(part, chosenSet, groups);
                    const standard = editingSaved ? savedStandards.get(part.id) ?? base : base;
                    const inherited = editingSaved || part.archived ? undefined : inheritedCounts[part.id];
                    const manual = !editingSaved && part.document?.manual ? part.document.qty : undefined;
                    const shown = editedCounts[part.key] ?? inherited ?? manual ?? base;
                    const off = !isParts && shown === 0;
                    const variant = bindingLabel(groups, part.variant_option_ids);
                    return (
                      <tr
                        key={part.key}
                        data-testid={`config-part-${part.id}`}
                        className={`border-t border-bambu-dark-tertiary text-white ${off ? 'opacity-50' : ''}`}
                      >
                        {!isParts && (
                          <td className={CELL}>
                            <input
                              type="checkbox"
                              checked={shown > 0}
                              aria-label={t('orders.lineConfig.inKitFor', { name: part.name })}
                              onChange={() =>
                                setCount(part, shown > 0 ? 0 : base > 0 ? base : Math.max(1, standardUnder(part, chosenSet)))
                              }
                              className="accent-bambu-green"
                            />
                          </td>
                        )}
                        <td className={CELL}>
                          <span className="flex items-start gap-2">
                            <LivePartThumb partId={part.archived ? 0 : part.id} image={part.image} name={part.name} kind={part.kind} size="sm" />
                            <span className="min-w-0">
                              <span className="[overflow-wrap:anywhere]">{part.name}</span>
                              {part.kind === 'purchased' && (
                                <span className={`ml-1.5 ${VARIANT_CHIP}`}>{t('orders.lineConfig.chip.bought')}</span>
                              )}
                              {part.archived && (
                                <span className={`ml-1.5 ${VARIANT_CHIP}`}>{t('orders.lines.archivedPart')}</span>
                              )}
                              {variant && (
                                <span className={`ml-1.5 ${VARIANT_CHIP}`}>
                                  {t('orders.lineConfig.chip.variant', { option: variant })}
                                </span>
                              )}
                              {!isParts && (part.id in body.part_counts || part.key in savedEdits || part.key in catalogEdits) && (
                                <span className="ml-1.5 inline-block rounded bg-bambu-green/20 px-1.5 py-px align-[1px] text-[11px] font-medium leading-4 text-bambu-green">
                                  {t('orders.lineConfig.chip.changed')}
                                </span>
                              )}
                            </span>
                          </span>
                        </td>
                        <td className={`${CELL} whitespace-nowrap`}>
                          <CountInput
                            value={shown}
                            min={0}
                            max={MAX_COUNT}
                            onCommit={(qty) => setCount(part, qty)}
                            ariaLabel={t(isParts ? 'orders.lineConfig.needFor' : 'orders.lineConfig.perUnitFor', {
                              name: part.name,
                            })}
                            className="w-[68px] rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-2 py-1 text-right tabular-nums text-white focus:border-bambu-green focus:outline-none"
                          />
                          {!isParts && (
                            <span className="ml-2 text-xs text-bambu-gray">
                              {standard > 0
                                ? t('orders.lineConfig.standardN', { n: standard })
                                : t('orders.lineConfig.outsideStandard')}
                            </span>
                          )}
                        </td>
                        {!isParts && (
                          <td className={`${CELL} tabular-nums`}>{shown > 0 ? shown * line.quantity : '–'}</td>
                        )}
                        <td className={CELL}>
                          {part.archived && part.kind === 'printed' ? '–' : (
                            <SourceCell part={part} sources={sourcesOf.get(part.id)}
                              loading={sources.isPending} failed={sources.isError} />
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </WorkshopTableScroll>
          </div>
        )}

        {dirty && (
          <>
            {!refreshing && (
              <Impact preview={preview} settled={settled} closed={combinationClosed}
                parts={product?.parts ?? []} onStaleRetry={refreshDraft} />
            )}
            {reviewRequired && revision != null && !refreshing && settled && preview.isSuccess && reviewVersion && (
              <label className="mt-2 flex items-center gap-2 text-sm text-white">
                <input type="checkbox" checked={reviewConfirmed} disabled={preview.isFetching}
                  onChange={(event) => setConfirmed(
                    event.target.checked ? { body: bodyKey, revision, version: reviewVersion } : null,
                  )} />
                {t(choicesChanged ? 'orders.lines.confirmVariantKit' : 'orders.lines.confirmPartRemoval')}
              </label>
            )}
          </>
        )}
        </fieldset>
      </div>
    ) : null;
}

/** «Source»: a bought part's purchase; a printed part's first sources, recommended first. */
function SourceCell({
  part,
  sources,
  loading,
  failed,
}: {
  part: Pick<ProductPart, 'kind'>;
  sources: PartSource[] | undefined;
  loading: boolean;
  failed: boolean;
}) {
  const { t } = useTranslation();
  if (part.kind === 'purchased') return <span className="text-bambu-gray">{t('orders.lineConfig.source.purchase')}</span>;
  if (loading) return <span className="text-bambu-gray">…</span>;
  if (failed) {
    return (
      <span className="text-bambu-gray" data-hint={t('orders.lineConfig.source.failed')}>
        –
      </span>
    );
  }
  // Only what the plan can print from: an unsliced file names a model but is no plate.
  // Two files of one model with the same plate and yield read the same — the second would say
  // nothing, so the cell shows sources a reader can tell apart (recommended first).
  const seen = new Set<string>();
  const list = (sources ?? [])
    .filter((s) => s.sliced)
    .sort((a, b) => Number(b.recommended) - Number(a.recommended))
    .filter((s) => {
      const label = `${s.printer_model ?? ''}|${s.plate_index}|${s.yield}`;
      if (seen.has(label)) return false;
      seen.add(label);
      return true;
    })
    .slice(0, SOURCES_SHOWN);
  if (list.length === 0) return <span className="text-amber-700 dark:text-amber-400">{t('orders.lineConfig.source.none')}</span>;
  return (
    <span className="flex flex-col gap-0.5">
      {list.map((s) => (
        <span key={s.plate_id} className="inline-flex items-center gap-1 whitespace-nowrap text-xs text-bambu-gray">
          {s.printer_model && <span className={MODEL_CHIP}>{s.printer_model}</span>}
          <span>{t('orders.lineConfig.source.plate', { n: s.plate_index, yield: s.yield })}</span>
        </span>
      ))}
    </span>
  );
}

/** The dry run's answer for this draft, said line by line (E5 F07). A part it drops shows the live
 *  product's picture beside its sentence (plan E6, D5): a picture changing does not re-ask the dry run.
 *
 *  A closed choice has no dry run (`closed`: the combination note says why). A dry run the server
 *  refused as `combination_unavailable` — the state said open, failed, or was not asked — is no
 *  failure to retry: asking again can only be refused again, so it says the refusal's own reasons
 *  and offers nothing; Save stays off, as for any dry run without an answer. */
function Impact({
  preview,
  settled,
  closed,
  parts,
  onStaleRetry,
}: {
  preview: UseQueryResult<LineConfigurationImpact>;
  settled: boolean;
  closed: boolean;
  parts: ProductPart[];
  onStaleRetry: () => void;
}) {
  const { t } = useTranslation();
  if (closed) return null;
  if (!settled || preview.isFetching || preview.isPending) {
    return <p className="text-sm text-bambu-gray" data-testid="line-config-impact">{t('orders.lineConfig.checking')}</p>;
  }
  if (preview.isError && isCombinationRefusal(preview.error)) {
    const reasons = preview.error.reasons ?? [];
    return (
      <p className="text-sm text-amber-700 dark:text-amber-400" data-testid="line-config-impact">
        {reasons.length > 0
          ? t('orders.combination.closed', { reasons: reasonsText(t, reasons) })
          : preview.error.message}
      </p>
    );
  }
  if (preview.isError) {
    return (
      <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="line-config-impact">
        <span className="text-amber-700 dark:text-amber-400">{preview.error.message}</span>
        <Button size="sm" variant="ghost" onClick={() => isConfigurationStale(preview.error) ? onStaleRetry() : preview.refetch()}>
          {t('common.retry')}
        </Button>
      </p>
    );
  }
  const impact = preview.data;
  const pictureOf = new Map(parts.map((p) => [p.id, p.image]));
  const lines: { key: string; text: string; part?: { id: number; name: string; image?: PartImageRef | null } }[] = [];
  if (impact.reserved_before !== impact.reserved_after) {
    const text = t('orders.lineConfig.impact.reserve', { before: impact.reserved_before, after: impact.reserved_after });
    lines.push({ key: text, text });
  }
  if (impact.finished_before !== impact.finished_after) {
    const text = t('orders.lineConfig.impact.ready', { before: impact.finished_before, after: impact.finished_after });
    lines.push({ key: text, text });
  }
  for (const change of impact.changes ?? []) {
    const text = t('orders.lines.kitChange', { name: change.name, before: change.per_before, after: change.per_after });
    lines.push({ key: `kit-${change.part_id}`, text });
  }
  for (const d of impact.dropping) {
    if (d.printed > 0 || d.queued > 0) {
      const text = t('orders.lineConfig.impact.dropping', { name: d.name, printed: d.printed, queued: d.queued });
      const image = pictureOf.has(d.part_id) ? pictureOf.get(d.part_id) : d.image;
      // Keyed by the part: two parts of one name and the same counts say the same sentence.
      lines.push({ key: `part-${d.part_id}`, text, part: { id: d.part_id, name: d.name, image } });
    }
  }
  return (
    <div className="space-y-0.5 text-sm text-amber-700 dark:text-amber-400" data-testid="line-config-impact">
      {lines.length > 0 ? (
        lines.map((l) =>
          l.part ? (
            <p key={l.key} className="flex items-start gap-1.5">
              <LivePartThumb partId={l.part.id} image={l.part.image} name={l.part.name} size="xs" />
              {l.text}
            </p>
          ) : (
            <p key={l.key}>{l.text}</p>
          ),
        )
      ) : (
        <p>{t('orders.lineConfig.impact.none')}</p>
      )}
    </div>
  );
}
