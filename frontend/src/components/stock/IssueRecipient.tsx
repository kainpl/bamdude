import { useTranslation } from 'react-i18next';
import { WAYBILL_MAX } from '../../api/client';
import { Button } from '../Button';
import { CustomerPicker } from '../pickers/CustomerPicker';
import { RecipientFields } from '../projects/fulfilment/RecipientFields';
import { WorkshopField } from '../workshop/WorkshopFormGrid';
import type { IssueRecipientState } from './useIssueRecipient';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none';

/** The customer, the contacts' state, the recipient's fields and the waybill. */
export function IssueRecipientFields({
  state,
  customerInputId,
  waybillInputId,
}: {
  state: IssueRecipientState;
  customerInputId: string;
  waybillInputId: string;
}) {
  const { t } = useTranslation();
  const { customerId, setCustomerId, waybill, setWaybill, recipient, editRecipient, contacts } = state;
  return (
    <>
      <WorkshopField label={t('stock.move.customer')} htmlFor={customerInputId} full>
        <CustomerPicker id={customerInputId} value={customerId} onChange={setCustomerId} />
      </WorkshopField>
      {customerId != null && (!contacts.isFetchedAfterMount || contacts.isError) && (
        <div data-testid="stock-move-contacts" className="col-span-full flex items-center gap-2 text-xs text-bambu-gray">
          {contacts.isError ? (
            <>
              <span>{t('stock.move.contactsFailed')}</span>
              <Button size="sm" variant="ghost" onClick={() => contacts.refetch()}>
                {t('common.retry')}
              </Button>
            </>
          ) : (
            <span role="status">{t('stock.move.contactsReading')}</span>
          )}
        </div>
      )}
      {customerId != null && <RecipientFields value={recipient} onChange={editRecipient} customerId={customerId} />}
      <WorkshopField label={t('orders.fulfil.waybill')} htmlFor={waybillInputId}>
        <input
          id={waybillInputId}
          value={waybill}
          maxLength={WAYBILL_MAX}
          onChange={(e) => setWaybill(e.target.value)}
          className={FIELD_CLASS}
        />
      </WorkshopField>
    </>
  );
}
