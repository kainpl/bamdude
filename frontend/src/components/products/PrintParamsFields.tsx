import { useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { ChevronDown, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { PartPrintParams, ProductPart } from '../../api/client';
import { useInnerEscape } from '../../hooks/useInnerEscape';
import { useSlicerProcessData } from '../../lib/slicerProcessData';
import { Select } from '../Select';
import { offeredChoices } from '../library/assembleForm';
import { useSlicerChoice } from '../slicing-setup/useSlicerChoice';
import { MATERIALS } from '../spool-form/constants';
import { WorkshopFormGrid } from '../workshop/WorkshopFormGrid';
import { PartPrintParams as SaidInALine } from './detail/PartPrintParams';
import { useParamLabel, usePrintEstimate } from './detail/paramWords';
import {
  paramFieldId, paramsBody, sameAlready, saysNothing, unreadOf, withoutWords, type ListField, type ParamsDraft, type ParamsField,
} from './printParamsDraft';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white focus:border-bambu-green focus:outline-none';
/** The server's bounds. */
const LIST_MAX = 10;
const LENGTH: Record<'infill_type' | 'color' | 'notes' | ListField, number> = {
  infill_type: 64, color: 64, notes: 2000, materials: 32, nozzles: 8,
};

/** The infills of the slicer this installation slices with; it is asked once the section is open. */
function useInfills(): string[] {
  const { forPresets } = useSlicerChoice(null);
  const { data } = useSlicerProcessData(forPresets);
  return useMemo(() => {
    const option = data?.schema.sparse_infill_pattern;
    const offered = forPresets && option ? offeredChoices(forPresets, 'sparse_infill_pattern', option) : null;
    return (offered ?? []).map((choice) => choice.value);
  }, [forPresets, data]);
}

function Cross({ value, onClick, disabled }: { value: string; onClick: () => void; disabled: boolean }) {
  const { t } = useTranslation();
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      aria-label={t('products.partDialog.params.remove', { value })}
      className="rounded text-bambu-gray hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
    >
      <X className="h-3 w-3" />
    </button>
  );
}

const CHIP = 'inline-flex items-center gap-1 rounded bg-bambu-dark-tertiary px-2 py-0.5 text-xs text-bambu-gray-light';

/** A list's values and the field that adds one: with Enter, or when it is left. */
function ListInput({ id, items, onChange, suggested, ...input }: {
  id: string;
  items: string[];
  onChange: (items: string[]) => void;
  suggested?: readonly string[];
  maxLength: number;
  inputMode?: 'decimal';
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const [text, setText] = useState('');
  const field = useRef<HTMLInputElement>(null);
  useInnerEscape(field, text !== '', () => setText(''));
  const add = () => {
    const value = text.trim();
    if (value !== '' && !items.includes(value)) onChange([...items, value]);
    setText('');
  };
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-1.5">
      {items.map((item) => (
        <span key={item} className={CHIP}>
          <span className="wrap-anywhere">{item}</span>
          <Cross value={item} onClick={() => onChange(items.filter((other) => other !== item))} disabled={input.disabled} />
        </span>
      ))}
      <input
        ref={field}
        id={id}
        type="text"
        {...input}
        list={suggested && `${id}-list`}
        value={text}
        placeholder={t('products.partDialog.params.add')}
        disabled={input.disabled || items.length >= LIST_MAX}
        onChange={(e) => setText(e.target.value)}
        onBlur={add}
        onKeyDown={(e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault(); // a value of the list, never the form's submit
          add();
        }}
        className={`${FIELD_CLASS} min-w-24 flex-1 basis-24`}
      />
      {suggested && (
        <datalist id={`${id}-list`}>
          {suggested.map((value) => <option key={value} value={value} />)}
        </datalist>
      )}
    </div>
  );
}

function Fields({ id, draft, onChange, disabled }: {
  id: string;
  draft: ParamsDraft;
  onChange: (draft: ParamsDraft) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const infills = useInfills();
  const label = useParamLabel();
  const set = (change: Partial<ParamsDraft>) => onChange({ ...draft, ...change });

  const row = (field: ParamsField, control: ReactNode, full = false) => {
    const unread = unreadOf(draft, field);
    return (
      <div key={field} className={`flex min-w-0 flex-col gap-1 ${full ? 'col-span-full' : ''}`}>
        <label htmlFor={paramFieldId(id, field)} className="text-sm text-bambu-gray-light">{label(field)}</label>
        {control}
        {unread !== null && (
          <p className="flex min-w-0 items-center gap-1 text-xs text-amber-700 dark:text-amber-400">
            {t('products.partDialog.params.unread')} <span className="wrap-anywhere">{unread}</span>
            <Cross value={unread} onClick={() => onChange(withoutWords(draft, field))} disabled={disabled} />
          </p>
        )}
      </div>
    );
  };
  const text = (field: 'layer_height' | 'wall_loops' | 'top_layers' | 'bottom_layers' | 'infill_percent' | 'infill_type' | 'color') => {
    const words = field === 'infill_type' || field === 'color';
    return row(field, (
      <input
        id={paramFieldId(id, field)}
        type="text"
        inputMode={words ? undefined : 'decimal'}
        maxLength={words ? LENGTH[field] : 8}
        list={field === 'infill_type' ? `${id}-infills` : undefined}
        value={draft[field]}
        onChange={(e) => set({ [field]: e.target.value })}
        className={`${FIELD_CLASS} ${words ? '' : 'tabular-nums'}`}
        disabled={disabled}
      />
    ));
  };
  const list = (field: ListField) => row(field, (
    <ListInput
      id={paramFieldId(id, field)}
      items={draft[field]}
      onChange={(items) => set({ [field]: items })}
      suggested={field === 'materials' ? MATERIALS : undefined}
      inputMode={field === 'nozzles' ? 'decimal' : undefined}
      maxLength={LENGTH[field]}
      disabled={disabled}
    />
  ));

  return (
    <WorkshopFormGrid>
      {(['layer_height', 'wall_loops', 'top_layers', 'bottom_layers', 'infill_percent', 'infill_type'] as const).map(text)}
      <datalist id={`${id}-infills`}>
        {infills.map((value) => <option key={value} value={value} />)}
      </datalist>
      {row('supports', (
        <Select
          id={paramFieldId(id, 'supports')}
          value={draft.supports === null ? '' : String(draft.supports)}
          onChange={(e) => set({ supports: e.target.value === '' ? null : e.target.value === 'true' })}
          disabled={disabled}
          className="w-full"
        >
          <option value="">{t('products.partDialog.params.notSaid')}</option>
          <option value="false">{t('common.no')}</option>
          <option value="true">{t('common.yes')}</option>
        </Select>
      ))}
      {text('color')}
      {list('materials')}
      {list('nozzles')}
      {row('notes', (
        <textarea
          id={paramFieldId(id, 'notes')}
          rows={2}
          maxLength={LENGTH.notes}
          value={draft.notes}
          onChange={(e) => set({ notes: e.target.value })}
          className={FIELD_CLASS}
          disabled={disabled}
        />
      ), true)}
    </WorkshopFormGrid>
  );
}

/**
 * How a printed part is printed (spec drukarmy-files §1): the fields, what its source said of them that nobody could
 * read, and the other parts of the product that are to be printed the same way. Closed, it says in a line what there
 * is. Nothing is put in the place of an empty field: it is «not said».
 */
export function PrintParamsFields({ id, open, onOpen, stored, draft, onChange, others, same, onSame, disabled }: {
  /** The fields' ids are made of it (`paramFieldId`). */
  id: string;
  open: boolean;
  onOpen: (open: boolean) => void;
  /** The parameters the part has. */
  stored: PartPrintParams | null | undefined;
  draft: ParamsDraft;
  onChange: (draft: ParamsDraft) => void;
  /** The other printed parts of the product. */
  others: ProductPart[];
  /** Those ticked to take the same. */
  same: readonly number[];
  onSame: (ids: number[]) => void;
  disabled: boolean;
}) {
  const { t } = useTranslation();
  const estimate = usePrintEstimate()(stored);
  const sameId = useId();
  const untouched = paramsBody(draft, stored) === undefined;
  const from = stored?.source?.from;
  const whose = untouched && !(saysNothing(draft) && draft.notes === '') && (from === 'drukarmy' || from === 'person') ? from : null;

  return (
    <section className="mb-3 flex min-w-0 flex-col gap-1 rounded-lg border border-bambu-dark-tertiary px-3 py-2">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => onOpen(!open)}
          className="inline-flex items-center gap-1.5 rounded text-sm font-semibold text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green"
        >
          <ChevronDown className={`h-4 w-4 transition-transform ${open ? '' : '-rotate-90'}`} aria-hidden="true" />
          {t('products.partDialog.params.title')}
        </button>
        {whose && <span className="text-xs text-bambu-gray">{t(`products.partDialog.params.source.${whose}`)}</span>}
      </div>
      {!open && untouched && <SaidInALine params={stored} />}
      {open && (
        <>
          <p className="text-xs leading-[18px] text-bambu-gray">{t('products.partDialog.params.hint')}</p>
          <Fields id={id} draft={draft} onChange={onChange} disabled={disabled} />
          {estimate.length > 0 && (
            <p className="text-xs text-bambu-gray">{t('products.partDialog.params.estimate', { said: estimate.join(' · ') })}</p>
          )}
          {others.length > 0 && !saysNothing(draft) && (
            <fieldset aria-describedby={`${sameId}-hint`} className="m-0 flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 border-0 p-0">
              <legend className="mb-1 p-0 text-sm text-bambu-gray-light">{t('products.partDialog.params.same')}</legend>
              {others.map((part) => {
                const already = sameAlready(draft, part.print_params);
                return (
                  <label key={part.id} className={`inline-flex min-w-0 items-center gap-1.5 text-sm ${already ? 'text-bambu-gray' : 'text-white'}`}>
                    <input
                      type="checkbox"
                      checked={!already && same.includes(part.id)}
                      onChange={(e) => onSame(e.target.checked ? [...same, part.id] : same.filter((other) => other !== part.id))}
                      disabled={disabled || already}
                      className="accent-bambu-green"
                    />
                    <span className="wrap-anywhere">
                      {part.name}
                      {already && ` – ${t('products.partDialog.params.sameAlready')}`}
                    </span>
                  </label>
                );
              })}
              <p id={`${sameId}-hint`} className="basis-full text-xs leading-[18px] text-bambu-gray">
                {t('products.partDialog.params.sameHint')}
              </p>
            </fieldset>
          )}
        </>
      )}
    </section>
  );
}
