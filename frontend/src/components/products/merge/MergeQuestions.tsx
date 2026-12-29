import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { MergeAnswers, MergePart, MergeTo, ProductMergePreview } from '../../../api/client';
import { LivePartThumb } from '../../PartThumb';
import { Select } from '../../Select';
import { field, newVariants, type MergePoint } from './mergeAnswers';

const NEW = 'new';
const HEADING = 'mb-2 text-sm font-medium text-white';
const NAME_MAX = 128;

interface QuestionsProps {
  shown: ProductMergePreview;
  said: Partial<MergeAnswers>;
  /** The preview is of these very answers. */
  isSettled: boolean;
  disabled: boolean;
  onAnswer: <P extends MergePoint>(point: P, id: number, value: MergeAnswers[P][number], isTyped?: boolean) => void;
}

/** What is asked, on the left as the second product has it, on the right what it is in the first. */
export function MergeQuestions({ shown, said, isSettled, disabled, onAnswer }: QuestionsProps) {
  const { t } = useTranslation();
  const { first, second } = shown;

  /** The answer on the screen: the server's own, once it is of what was said. */
  function now<P extends MergePoint>(point: P, id: number): MergeAnswers[P][number] | undefined {
    const known = shown.answers[point] as Record<number, MergeAnswers[P][number]>;
    const given = said[point] as Record<number, MergeAnswers[P][number]> | undefined;
    return !isSettled && given && id in given ? given[id] : known[id];
  }
  const because = (point: MergePoint, id: number) => {
    const why = shown.because[field(point, id)];
    return why && t(`products.mergeProduct.because.${why}`);
  };
  const problem = (point: MergePoint, id: number) => {
    const found = shown.problems.find((one) => one.field === field(point, id));
    if (!found) return undefined;
    if (found.code === 'two_into_one' && point === 'parts') return t('products.mergeProduct.problem.two_parts_into_one', { name: second.name });
    return t(`products.mergeProduct.problem.${found.code}`);
  };

  /** One of the first's, or a new one with a name. */
  const become = (point: 'groups' | 'options' | 'standing' | 'first_as', id: number, label: string, among: { id: number; name: string }[], isInner = false) => {
    const chosen = now(point, id) as MergeTo | undefined;
    const typed = (said[point]?.[id] as MergeTo | undefined)?.name;
    const row = `merge-${field(point, id)}`;
    const wrong = problem(point, id);
    const note = wrong ?? because(point, id);
    const described = { 'aria-describedby': note ? `${row}-note` : undefined, 'aria-invalid': wrong !== undefined };
    const isOnlyNew = among.length === 0;
    return (
      <Row key={row} id={row} label={label} isInner={isInner} note={note} isWrong={wrong !== undefined}>
        {!isOnlyNew && (
          <Select
            id={row}
            className="min-w-0 flex-[1_1_12rem]"
            value={chosen === undefined ? '' : chosen.to === null ? NEW : String(chosen.to)}
            onChange={({ target }) => onAnswer(point, id, { to: target.value === NEW ? null : Number(target.value) })}
            disabled={disabled}
            {...described}
          >
            {chosen === undefined && <option value="" disabled>{t('products.mergeProduct.choose')}</option>}
            <option value={NEW}>{t(point === 'groups' ? 'products.mergeProduct.newGroup' : 'products.mergeProduct.newVariant')}</option>
            {among.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
          </Select>
        )}
        {chosen?.to === null && (
          <input
            id={isOnlyNew ? row : undefined}
            type="text"
            maxLength={NAME_MAX}
            className="h-9 min-h-[44px] min-w-0 flex-[1_1_12rem] rounded-lg border border-bambu-dark-tertiary bg-bambu-dark px-3 text-sm text-white focus:border-bambu-green focus:outline-none disabled:opacity-50 md:min-h-0"
            aria-label={isOnlyNew ? undefined : t('products.mergeProduct.nameOf', { name: label })}
            value={typed ?? chosen.name ?? ''}
            onChange={({ target }) => onAnswer(point, id, { to: null, name: target.value }, true)}
            disabled={disabled}
            {...described}
          />
        )}
      </Row>
    );
  };

  const alone = first.groups.filter((group) => shown.asked.standing.includes(group.id));
  const only = first.parts.filter((part) => shown.asked.first_only.includes(part.id));
  const names = newVariants(shown);

  return (
    <>
      {(second.groups.length > 0 || alone.length > 0) && (
        <section className="mb-4">
          <h3 className={HEADING}>{t('products.mergeProduct.variants')}</h3>
          <div className="space-y-2">
            {second.groups.map((group) => {
              const into = first.groups.find((one) => one.id === (now('groups', group.id) as MergeTo | undefined)?.to);
              return (
                <div key={group.id} className="space-y-2">
                  {become('groups', group.id, group.name, first.groups)}
                  {group.options.map((option) => become('options', option.id, option.name, into?.options ?? [], true))}
                  {shown.asked.first_as.includes(group.id) &&
                    become('first_as', group.id, t('products.mergeProduct.firstAs', { name: first.name }), group.options, true)}
                </div>
              );
            })}
            {alone.length > 0 && (
              <>
                <p className="pt-1 text-sm text-bambu-gray break-words">{t('products.mergeProduct.standing', { name: second.name })}</p>
                {alone.map((group) => become('standing', group.id, group.name, group.options))}
              </>
            )}
          </div>
        </section>
      )}

      {(second.parts.length > 0 || only.length > 0) && (
        <section className="mb-4">
          <h3 className={HEADING}>{t('products.mergeProduct.parts')}</h3>
          <div className="space-y-2">
            {second.parts.map((part) => {
              const row = `merge-${field('parts', part.id)}`;
              const isLocked = part.id in shown.forced;
              const to = now('parts', part.id);
              const wrong = problem('parts', part.id);
              const note = wrong ?? (isLocked ? t('products.mergeProduct.locked') : because('parts', part.id));
              return (
                <Row key={part.id} id={row} label={part.name} note={note} isWrong={wrong !== undefined} part={part}>
                  <Select
                    id={row}
                    className="w-full min-w-0"
                    value={to == null ? NEW : String(to)}
                    onChange={({ target }) => onAnswer('parts', part.id, target.value === NEW ? null : Number(target.value))}
                    disabled={disabled || isLocked}
                    aria-describedby={note ? `${row}-note` : undefined}
                    aria-invalid={wrong !== undefined}
                  >
                    <option value={NEW}>{t('products.mergeProduct.newPart')}</option>
                    {first.parts
                      .filter((one) => one.kind === part.kind)
                      .map((one) => (
                        <option key={one.id} value={one.id}>
                          {one.ignored ? t('products.mergeProduct.notCounted', { name: one.name }) : one.name}
                        </option>
                      ))}
                  </Select>
                </Row>
              );
            })}
          </div>
          {only.length > 0 && (
            <fieldset className="mt-3 min-w-0 space-y-1">
              <legend className="text-sm text-bambu-gray break-words">{t('products.mergeProduct.onlyInFirst', { name: first.name })}</legend>
              {only.map((part) => (
                <label key={part.id} className="flex min-h-[44px] items-center gap-2 text-sm text-white md:min-h-0">
                  <input
                    type="checkbox"
                    className="accent-bambu-green"
                    checked={now('first_only', part.id) ?? false}
                    onChange={({ target }) => onAnswer('first_only', part.id, target.checked)}
                    disabled={disabled}
                  />
                  <LivePartThumb partId={part.id} image={part.image} name={part.name} kind={part.kind} size="sm" />
                  <span className="min-w-0 break-words">{`${part.name} ×${part.qty_per_unit}`}</span>
                </label>
              ))}
              {names.length > 0 && (
                <p className="text-xs text-bambu-gray break-words">{t('products.mergeProduct.enters', { names: names.join(', ') })}</p>
              )}
            </fieldset>
          )}
        </section>
      )}
    </>
  );
}

function Row({
  id,
  label,
  isInner = false,
  part,
  note,
  isWrong,
  children,
}: {
  id: string;
  label: string;
  isInner?: boolean;
  part?: MergePart;
  note?: string;
  isWrong: boolean;
  children: ReactNode;
}) {
  return (
    <div className="grid grid-cols-[minmax(0,2fr)_auto_minmax(0,3fr)] items-start gap-x-3 gap-y-1 max-[761px]:grid-cols-1">
      <div className={`flex min-w-0 items-center gap-2 text-sm md:min-h-9 ${isInner ? 'pl-4' : ''}`}>
        {part && <LivePartThumb partId={part.id} image={part.image} name={part.name} kind={part.kind} size="sm" />}
        <label htmlFor={id} className="min-w-0 break-words text-white">
          {label}
        </label>
        {part && <span className="whitespace-nowrap text-bambu-gray">{`×${part.qty_per_unit}`}</span>}
      </div>
      <span aria-hidden="true" className="leading-9 text-bambu-gray max-[761px]:hidden">
        →
      </span>
      <div className={`min-w-0 ${isInner ? 'max-[761px]:pl-4' : ''}`}>
        <div className="flex flex-wrap gap-2">{children}</div>
        {note && (
          <p id={`${id}-note`} className={`mt-0.5 text-xs leading-[18px] break-words ${isWrong ? 'text-red-600 dark:text-red-400' : 'text-bambu-gray'}`}>
            {note}
          </p>
        )}
      </div>
    </div>
  );
}
