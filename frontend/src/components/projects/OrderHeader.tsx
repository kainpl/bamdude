import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { ExternalLink, PackageCheck, PackagePlus, Pencil } from 'lucide-react';
import type { Order } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { canIssue } from '../../utils/workshopRights';
import { formatMoney } from '../../utils/currency';
import { formatCalendarDate, formatDateOnly } from '../../utils/date';
import { isOverdue } from '../../utils/orderDates';
import { Button } from '../Button';
import { contactTitle } from '../customers/contactFormat';
import { OrderCoverThumb } from './OrderCover';
import { orderCodeLabel } from './orderCode';
import { StatusBadge } from './StatusBadge';
import { PriorityBadge } from './PriorityBadge';
import { ResponsibleName } from './ResponsibleName';
import { OrderActionMenu } from './orderActions/OrderActionMenu';
import { toOrderRef } from './orderActions/orderRef';
import type { OrderActions, RunExtra } from './orderActions/useOrderActions';
import { useUiPreferences } from '../../hooks/useUiPreferences';
import { SectionLink } from '../workshop/SectionLink';

interface OrderHeaderProps {
  order: Order;
  /** The page's order action host (WS-13 E6 B01): every button and the menu run through it. */
  actions: OrderActions;
  /** What the header's runs add — the full order, and the view's forget-on-delete. */
  extra: RunExtra;
  /** «Stock & issue…» — offered when the order has something to assemble, receive or
   *  issue (spec workshop-order-issue, rule 26); the primary action on the QC stage. */
  fulfilment?: { primary: boolean };
  /** Drawn inside another page (the orders workspace): an h2 — the page has its own
   *  h1 — and «Open» to the full page as the first action. */
  embedded?: boolean;
  /** Where «Open» leads — the full page, on the section open here (WS-13 E3 F03). */
  openHref?: string;
}

/**
 * Who the order is for and what state it is in, in one compact block, and
 * every action on it (WS-13 E3 §C): a meta line (code · created), the title,
 * one row of facts in a fixed order, the description; on the right Edit, the
 * issue dialog and the bank button when they apply, the rest in one menu.
 *
 * ⚠️ **The lifecycle status is here, the stage is not** — the stage row under
 * the header says the stage; two badges would read as two different states.
 *
 * ⚠️ **The margin is the price over the cost WITH purchases**
 * (`margin_with_procurement`), the same cost the «Cost» tile shows. It is
 * rendered only beside a price, and null — one bought part has no price — is a
 * dash that says why, never a smaller number that looks known.
 *
 * ⚠️ **The bank button exists only while there is something to bank** (spec
 * D02 «conditional surplus action»). It gates on `bankable_surplus` — the
 * surplus MINUS what this order has already banked (Ruling 30) — never on the
 * surplus itself, a fact about the prints that banking never lowers.
 */
export function OrderHeader({
  order,
  actions,
  extra,
  fulfilment,
  embedded = false,
  openHref,
}: OrderHeaderProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  // The app-wide currency and date format, fetched the way every other screen
  // fetches them; the formatters cover the unresolved first paint.
  const { data: settings } = useUiPreferences();

  const canUpdate = hasPermission('orders:update');
  const active = order.status === 'active';
  const ref = toOrderRef(order);
  const bankable = order.figures.bankable_surplus;
  const margin = order.figures.margin_with_procurement;
  const tags = order.tags ? order.tags.split(',').map((tag) => tag.trim()).filter(Boolean) : [];
  const overdue = isOverdue(order);
  const shortDate = (value: string) => formatDateOnly(value, { day: 'numeric', month: 'short' }, settings?.date_format);
  const Title = embedded ? 'h2' : 'h1';

  return (
    <header className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
      {/* A real basis, not `flex-1` (E3-V01): with a zero basis the row never wraps and
          the title is squeezed beside the actions — one letter a line at 390. With 20rem
          the actions move under the title block as soon as the two do not fit (C06). */}
      <div className="flex min-w-0 grow basis-80 items-start gap-3">
        <OrderCoverThumb order={order} canEdit={canUpdate} onOpen={() => actions.run('cover', ref, extra)} />
        <div className="min-w-0">
          <p data-testid="order-meta" className="text-xs text-bambu-gray break-words">
            {orderCodeLabel(t, order.code, order.external_id)} ·{' '}
            {t('orders.header.created', { date: shortDate(order.created_at) })}
          </p>
          <Title className="mt-0.5 mb-2 text-2xl leading-8 font-semibold text-white break-words">{order.name}</Title>

          <div data-testid="order-facts" className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm text-bambu-gray-light">
            {order.customer_id != null ? (
              <SectionLink
                data-fact="customer"
                to={`/customers/${order.customer_id}`}
                className="font-medium text-white hover:underline"
              >
                {order.customer_name}
              </SectionLink>
            ) : (
              <span data-fact="customer" className="text-bambu-gray">
                {t('orders.header.noCustomer')}
              </span>
            )}
            {order.contact && (
              <span data-fact="contact">
                {t('orders.header.contact', { name: contactTitle(order.contact) })}
                {order.contact.phone && (
                  <>
                    {' · '}
                    <a href={`tel:${order.contact.phone.replace(/[^\d+]/g, '')}`} className="hover:text-white">
                      {order.contact.phone}
                    </a>
                  </>
                )}
              </span>
            )}
            <span data-fact="status">
              <StatusBadge status={order.status} />
            </span>
            {order.priority !== 'normal' && (
              <span data-fact="priority">
                <PriorityBadge priority={order.priority} />
              </span>
            )}
            <span data-fact="due" data-overdue={overdue ? 'true' : undefined} className={overdue ? 'text-red-600 dark:text-red-500' : ''}>
              {t('orders.header.due', {
                date: order.due_date
                  ? formatCalendarDate(order.due_date, { day: 'numeric', month: 'short' }, settings?.date_format)
                  : '–',
              })}
              {overdue && ` · ${t('orders.header.overdue')}`}
            </span>
            <span data-fact="responsible" className="inline-flex items-center">
              <span className="sr-only">{t('orders.header.responsible')} </span>
              {order.responsible_name ? (
                <ResponsibleName name={order.responsible_name} />
              ) : (
                <span className="text-bambu-gray">{t('orders.header.noResponsible')}</span>
              )}
            </span>
            {order.price != null && (
              <span data-fact="price">
                {t('orders.header.price')}{' '}
                <span className="text-white tabular-nums">{formatMoney(order.price, settings?.currency)}</span>
                {' · '}
                {t('orders.header.marginShort')}{' '}
                {margin != null ? (
                  <b data-testid="order-margin" className={`font-semibold tabular-nums ${margin < 0 ? 'text-red-600 dark:text-red-500' : 'text-bambu-green'}`}>
                    {formatMoney(margin, settings?.currency)}
                  </b>
                ) : (
                  <span data-testid="order-margin" data-hint={t('orders.header.marginUnknown')}>
                    –<span className="sr-only"> ({t('orders.header.marginUnknown')})</span>
                  </span>
                )}
              </span>
            )}
            {order.url && (
              <a
                data-fact="url"
                href={order.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-bambu-green hover:underline"
              >
                <ExternalLink className="w-4 h-4" />
                {t('orders.header.url')}
              </a>
            )}
            {tags.length > 0 && (
              <span data-fact="tags" className="inline-flex flex-wrap gap-x-2 text-xs text-blue-700 dark:text-blue-400">
                {tags.map((tag) => (
                  <span key={tag}>#{tag}</span>
                ))}
              </span>
            )}
          </div>

          {/* The description was stored and edited but shown nowhere (spec workshop-lists, rule 17). */}
          {order.description?.trim() && (
            <p data-testid="order-description" className="mt-2.5 text-sm leading-5 text-bambu-gray-light whitespace-pre-line">
              {order.description}
            </p>
          )}
        </div>
      </div>

      <div data-testid="order-actions" className="flex flex-wrap items-center gap-2">
        {embedded && (
          <Link
            to={openHref ?? `/projects/${order.id}`}
            aria-label={t('orders.header.openFull', { code: order.code })}
            className="inline-flex items-center gap-1.5 rounded-lg border border-bambu-dark-tertiary bg-bambu-dark-tertiary px-3 py-1.5 text-sm font-medium text-white hover:bg-bambu-gray-dark"
          >
            <ExternalLink className="w-4 h-4" />
            {t('orders.header.open')}
          </Link>
        )}
        {canUpdate && (
          <Button variant="secondary" size="sm" onClick={() => actions.run('edit', ref, extra)}>
            <Pencil className="w-4 h-4" />
            {t('orders.header.edit')}
          </Button>
        )}
        {canIssue(hasPermission) && active && fulfilment && (
          <Button
            variant={fulfilment.primary ? 'primary' : 'secondary'}
            size="sm"
            data-testid="order-fulfilment"
            onClick={() => actions.run('fulfil', ref, { ...extra, mode: 'all', complete: false })}
          >
            <PackageCheck className="w-4 h-4" />
            {t('orders.header.fulfil')}
          </Button>
        )}
        {canIssue(hasPermission) && bankable > 0 && (
          <Button
            variant="secondary"
            size="sm"
            data-testid="order-bank-surplus"
            onClick={() => actions.run('bank', ref, extra)}
            data-hint={t('orders.header.bankHint')}
          >
            <PackagePlus className="w-4 h-4" />
            {t('stock.bank.actionCount', { count: bankable })}
          </Button>
        )}
        <OrderActionMenu order={ref} context="detail" actions={actions} extra={extra} />
      </div>
    </header>
  );
}
