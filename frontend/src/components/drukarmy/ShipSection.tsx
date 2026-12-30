import { useTranslation } from 'react-i18next';

import { DrukarmyIcon } from '../BrandIcons';
import { FailureNote } from '../FailureNote';
import { ReportFields } from './ReportFields';
import { RestoreTake } from './RestoreTake';
import type { ShipReport } from './useShipReport';

/** What PrintArmy is told of the goods a dispatch note hands over: in the window that issues them. */
export function ShipSection({ orderId, ship, waybill, offline }: {
  orderId: number;
  ship: ShipReport;
  waybill: string;
  /** PrintArmy has just not answered. */
  offline: boolean;
}) {
  const { t } = useTranslation();
  const { block, shipping, units, there } = ship;
  if (ship.reading) return <p role="status" className="text-sm text-bambu-gray">{t('drukarmyShip.reading')}</p>;
  if (ship.failed) return <FailureNote text={t('drukarmyShip.notRead', { reason: ship.failed.message })} onRetry={ship.readAgain} />;
  if (block === null || shipping === null || (units === 0 && !there)) return null;
  const whyNot =
    shipping.why_not === 'not_accepted' ? t('drukarmyShip.whyNot.notAccepted')
      : block.mine ? t('drukarmyShip.whyNot.mine')
        : block.taken_by ? t('drukarmyShip.whyNot.other', { name: block.taken_by }) : t('drukarmyShip.whyNot.nobody');
  const title = t('drukarmyShip.title');
  return (
    <section aria-label={title} className="space-y-3 rounded-lg border border-bambu-dark-tertiary p-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {ship.can ? (
          <label className="flex items-center gap-2 font-semibold text-white">
            <input
              type="checkbox"
              className="h-4 w-4 shrink-0 accent-bambu-green"
              checked={ship.on}
              onChange={(event) => ship.setWanted(event.target.checked)}
            />
            <DrukarmyIcon className="w-5 h-5 shrink-0" />
            {t('drukarmyShip.report')}
          </label>
        ) : (
          <h3 className="flex items-center gap-2 font-semibold text-white">
            <DrukarmyIcon className="w-5 h-5 shrink-0" />
            {title}
          </h3>
        )}
        <span className="text-white">{t('drukarmyShip.quantity', { count: units })}</span>
      </div>
      {there ? (
        <>
          <p className="text-bambu-gray-light">{t('drukarmyShip.there', { count: there.quantity })}</p>
          {units !== there.quantity && (
            <p className="text-amber-700 dark:text-amber-400">{t('drukarmyShip.thereExactly', { count: there.quantity })}</p>
          )}
        </>
      ) : !ship.can ? (
        <p className="text-amber-700 dark:text-amber-400">{whyNot}</p>
      ) : (
        <>
          {shipping.cancelled && (
            <div className="space-y-2">
              <p className="text-bambu-gray-light">{t('drukarmyShip.cancelled')}</p>
              <RestoreTake orderId={orderId} take={block.take} />
            </div>
          )}
          {ship.on && (
            <>
              {!block.mine && block.taken_by && (
                <p className="text-bambu-gray-light">{t('drukarmyShip.inNameOf', { name: block.taken_by })}</p>
              )}
              {offline && <p className="text-amber-700 dark:text-amber-400">{t('drukarmyShip.offline')}</p>}
              <ReportFields
                orderId={orderId}
                draft={ship.report}
                quantity={units}
                waybill={waybill}
                requestId={block.request_id}
                code={shipping.product_code}
              />
            </>
          )}
        </>
      )}
    </section>
  );
}
