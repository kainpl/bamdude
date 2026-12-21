/**
 * Picking a downtime's cause, by category.
 *
 * `CausePicker` is the dialog (the record page, and the printer card after
 * maintenance mode opened a record); `CauseOptions` is the same list as the
 * `<optgroup>`s of a select (the bulk and manual dialogs). Both offer only
 * causes that are not archived — except the one the record already has, which
 * stays shown so the choice reads as it is — and only those the server offers
 * for the record's printer (a cause's models and Swap Mode).
 */
import { useTranslation } from 'react-i18next';
import { Check, Tag } from 'lucide-react';
import type { DowntimeCause, DowntimeCauseScope } from '../../api/client';
import { Modal } from '../Modal';
import { Button } from '../Button';
import { groupCauses, useDowntimeCauses } from './causes';

/** The causes as the option groups of a `<Select>`; the caller gives the empty option. */
export function CauseOptions({ causes, currentId = null }: { causes: DowntimeCause[]; currentId?: number | null }) {
  const { t } = useTranslation();
  return (
    <>
      {groupCauses(causes, currentId).map((group) => (
        <optgroup key={group.category} label={t(`downtime.categories.${group.category}`)}>
          {group.causes.map((cause) => (
            <option key={cause.id} value={cause.id}>{cause.name}</option>
          ))}
        </optgroup>
      ))}
    </>
  );
}

interface CausePickerProps {
  title: string;
  /** The record the cause is for: the list holds what fits its printer. */
  scope: DowntimeCauseScope;
  intro?: string;
  currentId?: number | null;
  busy?: boolean;
  /** The footer button: «Skip» after maintenance mode, «Cancel» elsewhere. */
  dismissLabel: string;
  onPick: (causeId: number) => void;
  onDismiss: () => void;
}

export function CausePicker({ title, scope, intro, currentId = null, busy = false, dismissLabel, onPick, onDismiss }: CausePickerProps) {
  const { t } = useTranslation();
  const { data: causes, isLoading } = useDowntimeCauses(scope);
  const groups = groupCauses(causes ?? [], currentId);

  return (
    <Modal bodyClassName="p-4"
      title={title}
      icon={<Tag className="w-5 h-5 text-bambu-green" />}
      onClose={onDismiss}
      closeDisabled={busy}
      footer={
        <Button variant="secondary" onClick={onDismiss} disabled={busy}>
          {dismissLabel}
        </Button>
      }
    >
      <div className="space-y-4">
        {intro && <p className="text-sm text-bambu-gray">{intro}</p>}
        {isLoading ? (
          <p className="text-sm text-bambu-gray">{t('common.loading')}</p>
        ) : groups.length === 0 ? (
          <p className="text-sm text-bambu-gray">{t('downtime.picker.none')}</p>
        ) : (
          groups.map((group) => (
            <section key={group.category} className="space-y-2">
              <h3 className="text-xs font-medium uppercase tracking-wide text-bambu-gray">
                {t(`downtime.categories.${group.category}`)}
              </h3>
              <div className="flex flex-wrap gap-2">
                {group.causes.map((cause) => {
                  const current = cause.id === currentId;
                  return (
                    <button
                      key={cause.id}
                      type="button"
                      disabled={busy}
                      aria-pressed={current}
                      onClick={() => onPick(cause.id)}
                      className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-sm transition-colors disabled:opacity-50 ${
                        current
                          ? 'border-bambu-green bg-bambu-green/15 text-bambu-green'
                          : 'border-bambu-dark-tertiary text-white hover:border-bambu-green/60 hover:bg-bambu-dark-tertiary'
                      }`}
                    >
                      {current && <Check className="w-3.5 h-3.5" />}
                      {cause.name}
                    </button>
                  );
                })}
              </div>
            </section>
          ))
        )}
      </div>
    </Modal>
  );
}
