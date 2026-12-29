import { useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';

import { api, ApiError, type DrukArmyLineWish, type DrukArmyRequest, type DrukArmyUnorderedTake } from '../../api/client';
import { useAuth } from '../../contexts/AuthContext';
import { invalidateOrderViews, invalidateProductCatalog, invalidateProductFiles } from '../../utils/queryInvalidation';
import { formatWeight } from '../../utils/weight';
import { Button } from '../Button';
import { Select } from '../Select';
import { WorkshopDialog } from '../workshop/WorkshopDialog';
import { WorkshopField, WorkshopFormGrid } from '../workshop/WorkshopFormGrid';
import { byFarmStock, useFarmFilament } from './farmFilament';
import { inLanguage, takenWords, useLabels, usePick, useVariantWords } from './requestText';

const FIELD_CLASS =
  'w-full px-3 py-2 bg-bambu-dark border border-bambu-dark-tertiary rounded-lg text-white text-sm focus:border-bambu-green focus:outline-none disabled:opacity-50';
/** The routes' own caps. */
const QUANTITY_MAX = 100_000;
const COLOR_MAX = 64;
/** Words of DrukArmy's that name no colour. */
const NO_COLOR = ['any', 'indesc'];
/** Refusals that are cured in Settings: the connection, or the folder. */
const CURED_IN_SETTINGS = ['drukarmy_take_scope_missing', 'drukarmy_not_connected', 'drukarmy_ended', 'drukarmy_folder_unwritable'];

/** BamDude said no in words, so nothing was taken. After a broken connection or a proxy's page nobody knows. */
const isRefusal = (error: Error) => error instanceof ApiError && (error.code !== undefined || error.status < 500);

function SettingsLink({ label }: { label: string }) {
  const { hasPermission } = useAuth();
  if (!hasPermission('settings:read')) return null;
  return (
    // Beside BamDude: what is typed here stays.
    <Link to="/settings?tab=network#card-drukarmy" target="_blank" className="whitespace-nowrap text-bambu-green hover:underline">
      {label}
    </Link>
  );
}

/**
 * Takes a DrukArmy request and makes its order, or makes the order of a take there already is.
 *
 * A take is a promise to people: one press sends one request, and nothing is ever sent by itself.
 * Whoever has takes of the request already, from a lost answer or another device, is told of them
 * and takes more beside them by a button of its own.
 */
export function TakeDialog({ of, onClose }: { of: DrukArmyRequest | DrukArmyUnorderedTake; onClose: () => void }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const pick = usePick();
  const label = useLabels();
  const variantWords = useVariantWords();
  const request = 'take_id' in of ? null : of;
  const [takeId, setTakeId] = useState('take_id' in of ? of.take_id : null);
  /** The takes of this request the person was told of and takes more beside. */
  const known = useRef<number[]>([]);

  // The smallest batch is DrukArmy's wish: makers agree on less with the curator, and it is taken.
  const [quantity, setQuantity] = useState(String(of.minimum ?? 1));
  const quantityReads = /^[0-9]+$/.test(quantity) && Number(quantity) >= 1 && Number(quantity) <= QUANTITY_MAX;
  const isBelow = takeId === null && of.minimum !== null && Number(quantity) < of.minimum;

  // The names as DrukArmy's filter gives them, so the farm's stock is counted the same way.
  const stock = useFarmFilament(useMemo(() => of.materials.map((name, id) => ({ id, name, count: null })), [of.materials]));
  const materials = byFarmStock(of.materials, stock);
  const [picked, setPicked] = useState<string | null>(null);
  const material = materials.find(({ name }) => name === picked) ?? materials[0];
  const [color, setColor] = useState(() =>
    (request?.colors ?? []).filter((key) => !NO_COLOR.includes(key)).map(label.color).join(', ').slice(0, COLOR_MAX),
  );

  const folder = useQuery({ queryKey: ['drukarmyFolder'], queryFn: api.drukarmyFolder });
  const preferences = useQuery({ queryKey: ['ui-preferences'], queryFn: api.getUiPreferences });
  // A folder is named in the farm's language, whoever takes.
  const folderName = [of.code, inLanguage(of.name, preferences.data?.language ?? 'en')].filter(Boolean).join(' ');

  const product = useQuery({
    queryKey: ['drukarmyProduct', of.code],
    queryFn: of.code ? () => api.drukarmyProduct(of.code as string) : skipToken,
    // Somebody may have given a product the code since the last dialog.
    gcTime: 0,
    // The take waits for the answer, and is possible without one.
    retry: false,
  });
  const { hasPermission } = useAuth();
  const variant = variantWords(of.options);
  const [isSeparate, setIsSeparate] = useState(false);
  const mayBeSeparate = !!product.data && !product.data.linked;

  const sending = useRef(false);
  const send = useMutation({
    mutationFn: (take: number | null) => {
      const wish: DrukArmyLineWish = {
        material: material?.type ?? null,
        material_name: material?.type ? material.name : null,
        color: color.trim() || null,
        ...(mayBeSeparate && isSeparate && { separate_product: true }),
      };
      if (take !== null || !request) return api.drukarmyOrderTake(take as number, wish);
      return api.drukarmyTake(request.id, { quantity: Number(quantity), known: known.current, ...wish });
    },
    onSuccess: ({ state, take_id, project_id }) => {
      if (state === 'taken') setTakeId(take_id);
      if (state !== 'ordered' || project_id === null) return;
      invalidateOrderViews(queryClient);
      // The take may have changed a product there was.
      invalidateProductCatalog(queryClient);
      invalidateProductFiles(queryClient);
      for (const key of ['product', 'product-estimate', 'library-folders']) void queryClient.invalidateQueries({ queryKey: [key] });
      navigate(`/projects/${project_id}`);
    },
    onSettled: () => {
      sending.current = false;
      for (const key of ['drukarmyTakes', 'drukarmyRequests', 'drukarmyRequest']) void queryClient.invalidateQueries({ queryKey: [key] });
    },
  });
  // A disabled button is drawn after the press: a second one may come before that.
  const press = (take = takeId) => {
    if (sending.current) return;
    sending.current = true;
    send.mutate(take);
  };

  const answer = send.data?.state;
  const own = (takeId === null && answer === 'already' && send.data?.own) || [];
  const latest = own.at(0);
  const lost = takeId === null && (answer === 'lost' || (send.error !== null && !isRefusal(send.error)));
  const alert =
    lost ? t('drukarmyTake.lost', { retry: t('common.retry') })
    : latest ? t('drukarmyTake.already', { left: own.reduce((sum, { reserved, shipped }) => sum + reserved - shipped, 0) })
    : answer === 'taken' ? t('drukarmyTake.taken', { reason: send.data?.reason ?? '' })
    : send.error ? (
      <>
        {send.error.message}{' '}
        {CURED_IN_SETTINGS.includes((send.error instanceof ApiError && send.error.code) || '') && (
          <SettingsLink label={t('drukarmyRequests.openSettings')} />
        )}
      </>
    )
    : undefined;
  const left = request && request.quantity !== null && request.reserved !== null ? Math.max(0, request.quantity - request.reserved) : null;
  const action =
    latest && latest.project_id !== null ? t('orders.fromFiles.openOrder')
    : latest || takeId !== null ? t('drukarmyTake.createOrder')
    : lost ? t('common.retry')
    : t('drukarmyTake.title');
  const act = () => {
    if (!latest) return press();
    if (latest.project_id !== null) return navigate(`/projects/${latest.project_id}`);
    setTakeId(latest.take_id);
    setQuantity(String(latest.reserved));
    press(latest.take_id);
  };
  const takeMore = () => {
    known.current = own.map(({ take_id }) => take_id);
    press();
  };

  return (
    <WorkshopDialog
      title={t(request ? 'drukarmyTake.title' : 'drukarmyTake.createOrder')}
      subtitle={[[of.code, pick(of.name)].filter(Boolean).join(' '), variant].filter(Boolean).join(' · ')}
      pending={send.isPending}
      error={alert}
      onClose={onClose}
      // On the left, for the others wrap on a phone: never where the pressed button was, so a second tap takes nothing.
      summary={latest && (
        <Button variant="secondary" onClick={takeMore} disabled={!quantityReads}>
          {t('drukarmyTake.more', { quantity })}
        </Button>
      )}
      footer={
        <>
          <Button variant="secondary" onClick={onClose} disabled={send.isPending}>
            {/* What was taken stays taken. */}
            {t(request && takeId !== null ? 'common.close' : 'common.cancel')}
          </Button>
          <Button onClick={act} disabled={send.isPending || product.isLoading || (takeId === null && !latest && !quantityReads)}>
            {send.isPending && <Loader2 className="w-4 h-4 animate-spin" />}
            {action}
          </Button>
        </>
      }
    >
      <WorkshopFormGrid>
        {request ? (
          <WorkshopField
            label={t('drukarmyTake.quantity')}
            htmlFor="drukarmy-take-quantity"
            full
            hint={
              quantityReads
                ? [
                    of.minimum !== null && t(isBelow ? 'drukarmyTake.belowMinimum' : 'drukarmyTake.minimum', { count: of.minimum }),
                    left !== null && t('drukarmyTake.left', { count: left }),
                  ].filter(Boolean).join(' · ') || undefined
                : <span className="text-red-600 dark:text-red-400">{t('drukarmyTake.wholeNumber', { maximum: QUANTITY_MAX })}</span>
            }
          >
            <input
              id="drukarmy-take-quantity"
              type="number"
              inputMode="numeric"
              min={1}
              max={QUANTITY_MAX}
              step={1}
              value={quantity}
              onChange={(event) => setQuantity(event.target.value)}
              disabled={takeId !== null || send.isPending}
              aria-invalid={!quantityReads}
              aria-describedby="drukarmy-take-quantity-hint"
              className={`${FIELD_CLASS} sm:w-40`}
            />
          </WorkshopField>
        ) : (
          <p className="col-span-full text-sm text-white">{takenWords(of as DrukArmyUnorderedTake, t)}</p>
        )}
        {material && (
          <WorkshopField label={t('orders.lineEdit.material')} htmlFor="drukarmy-take-material" hint={t('orders.lineEdit.materialHint')}>
            <Select
              id="drukarmy-take-material"
              className="w-full"
              value={material.name}
              onChange={(event) => setPicked(event.target.value)}
              disabled={send.isPending}
              aria-describedby="drukarmy-take-material-hint"
            >
              {materials.map(({ name, grams }) => (
                <option key={name} value={name}>
                  {grams > 0 ? t('drukarmyTake.materialLeft', { name, weight: formatWeight(grams, t) }) : name}
                </option>
              ))}
            </Select>
          </WorkshopField>
        )}
        <WorkshopField label={t('orders.lineEdit.color')} htmlFor="drukarmy-take-color" hint={t('orders.lineEdit.colorHint')}>
          <input
            id="drukarmy-take-color"
            type="text"
            maxLength={COLOR_MAX}
            value={color}
            onChange={(event) => setColor(event.target.value)}
            disabled={send.isPending}
            aria-describedby="drukarmy-take-color-hint"
            className={FIELD_CLASS}
          />
        </WorkshopField>
      </WorkshopFormGrid>
      {product.data && (
        <div className="mb-3 space-y-2 text-sm">
          <p className={`break-words ${mayBeSeparate ? 'text-white' : 'text-bambu-gray'}`}>
            {mayBeSeparate && `${t('drukarmyTake.product.known', { name: product.data.name, code: of.code })} `}
            {!mayBeSeparate ? t('drukarmyTake.product.linked', { name: product.data.name })
              : variant ? t('drukarmyTake.product.joinsWithVariant', { variant })
              : t('drukarmyTake.product.joins')}{' '}
            {hasPermission('products:read') && (
              // Beside BamDude: what is typed here stays.
              <Link to={`/products/${product.data.id}`} target="_blank" className="whitespace-nowrap text-bambu-green hover:underline">
                {t('drukarmyTake.product.open')}
              </Link>
            )}
          </p>
          {mayBeSeparate && (
            <label className="flex items-center gap-2 text-white">
              <input
                type="checkbox"
                checked={isSeparate}
                onChange={(event) => setIsSeparate(event.target.checked)}
                disabled={send.isPending}
              />
              {t('drukarmyTake.product.separate')}
            </label>
          )}
        </div>
      )}
      {folder.data && (
        <p className="text-sm text-bambu-gray break-words">
          {folder.data.path === null
            ? t('drukarmy.folder.gone')
            : t('drukarmyTake.files', { path: `${folder.data.path} / ${folderName}` })}{' '}
          <SettingsLink label={t('drukarmyTake.changeFolder')} />
        </p>
      )}
    </WorkshopDialog>
  );
}
