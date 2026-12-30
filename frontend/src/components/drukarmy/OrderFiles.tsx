import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { AlertTriangle, Check, CircleSlash, Clock, Cog, HelpCircle, Loader2 } from 'lucide-react';

import type { DrukArmyOrderFile, LinePrintGroups, Order, OrderPrintGroups, PrintGroup, PrintGroupFile } from '../../api/client';
import { Button } from '../Button';
import { PartPrintEstimate, PartPrintParams } from '../products/detail/PartPrintParams';
import { GroupActions } from '../projects/printGroups/GroupActions';
import { GroupParams } from '../projects/printGroups/GroupParams';
import { GroupPlates } from '../projects/printGroups/GroupPlates';
import { useGroupWords } from '../projects/printGroups/groupWords';
import { usePrepare } from '../projects/printGroups/prepareContext';
import { usePrintGroups } from '../projects/printGroups/usePrintGroups';
import { SectionLink } from '../workshop/SectionLink';

const STATE_ICON = {
  waiting: <Clock className="w-3.5 h-3.5 text-bambu-gray" />,
  loading: <Loader2 className="w-3.5 h-3.5 animate-spin text-bambu-gray" />,
  ready: <Check className="w-3.5 h-3.5 text-bambu-green" />,
  failed: <AlertTriangle className="w-3.5 h-3.5 text-red-600 dark:text-red-400" />,
  withheld: <CircleSlash className="w-3.5 h-3.5 text-bambu-gray" />,
  unknown: <HelpCircle className="w-3.5 h-3.5 text-bambu-gray" />,
};

const wordsTone = ({ state, newer, updating }: DrukArmyOrderFile) => {
  if (state === 'failed') return 'text-red-600 dark:text-red-400';
  return newer && !updating ? 'text-amber-700 dark:text-amber-400' : 'text-bambu-gray';
};

/** How a file stands, in words; null – it is here and there is nothing to add. */
function useFileWords() {
  const { t } = useTranslation();
  return ({ state, error, newer, updating }: DrukArmyOrderFile): string | null => {
    const why = error && t(`drukarmyOrder.why.${error}`, { defaultValue: error });
    if (state === 'unknown') return null;
    if (state !== 'ready') return state === 'failed' && why ? t('drukarmyOrder.failed', { why }) : t(`drukarmyOrder.state.${state}`);
    if (updating) return t('drukarmyOrder.updating');
    if (newer) return why ? t('drukarmyOrder.newerFailed', { why }) : t('drukarmyOrder.newer');
    // Any other reason was of a version that is not there any more.
    return error === 'unlisted' ? why : null;
  };
}

function FileRow({ file, children }: { file: DrukArmyOrderFile; children: ReactNode }) {
  const words = useFileWords()(file);
  return (
    <li className="flex items-start gap-2 text-sm">
      <span className="mt-0.5 shrink-0">{STATE_ICON[file.updating ? 'loading' : file.state]}</span>
      <div className="min-w-0">
        <p className="break-words text-white">
          {file.library_file_id !== null ? (
            <Link to={`/files?selected=${file.library_file_id}`} className="hover:text-bambu-green hover:underline">{file.name}</Link>
          ) : (
            file.name
          )}{' '}
          <span className="text-bambu-gray">×{file.qty}</span>
        </p>
        {words && <p className={`text-xs ${wordsTone(file)}`}>{words}</p>}
        {children}
      </div>
    </li>
  );
}

function FileList({ label, children }: { label: string; children: ReactNode }) {
  return <ul aria-label={label} className="grid gap-x-6 gap-y-2 sm:grid-cols-2">{children}</ul>;
}

interface InGroup {
  file: DrukArmyOrderFile;
  model: PrintGroupFile;
}

/** A model beside the others of its group: what is only its own. */
function ModelRow({ file, model, line }: InGroup & { line: LinePrintGroups }) {
  const { t } = useTranslation();
  const words = useGroupWords();
  const { asked, problem } = model;
  // What is asked for the file: the line's own material was not asked by PrintArmy.
  const facts = asked ? words.all({ params: asked, infill_unread: false }, { ...line, material: null }) : [];
  const warning = 'text-xs text-amber-700 dark:text-amber-400 break-words';
  return (
    <FileRow file={file}>
      {(problem === 'too_large' || problem === 'no_step') && <p className={warning}>{t(`prepare.why.${problem}`)}</p>}
      {facts.length > 0 && <p className={warning}>{t('drukarmyOrder.asked', { facts: facts.join(' · ') })}</p>}
      <PartPrintEstimate params={file.params} />
    </FileRow>
  );
}

/** A project somebody made already is not assembled: it is sliced as it is, and its yield is a person's to say. */
const isProject = ({ name }: DrukArmyOrderFile) => /\.3mf$/i.test(name) && !/\.gcode\.3mf$/i.test(name);

function OtherRow({ file, productId }: { file: DrukArmyOrderFile; productId: number | null }) {
  const { t } = useTranslation();
  const prepare = usePrepare();
  const { library_file_id: id } = file;
  return (
    <FileRow file={file}>
      <PartPrintParams params={file.params} />
      {isProject(file) && (
        <>
          <p className="text-xs text-bambu-gray">
            {t('drukarmyOrder.project')}{' '}
            {productId !== null && (
              <SectionLink action to={`/products/${productId}#files`} className="underline">{t('drukarmyOrder.openProduct')}</SectionLink>
            )}
          </p>
          {id !== null && prepare?.canSlice && (
            <Button
              size="sm"
              className="mt-1"
              onClick={() => prepare.slice({ id, name: file.name, assembled: false })}
              aria-label={t('fileManager.assemble.sliceFile', { name: file.name })}
            >
              <Cog className="mr-1 h-3.5 w-3.5" />
              {t('slice.action')}
            </Button>
          )}
        </>
      )}
    </FileRow>
  );
}

interface FilesOfGroup {
  line: LinePrintGroups;
  group: PrintGroup;
  files: InGroup[];
}

/** The request's files by the groups they are printed in, in the order of the groups. */
function byGroup(files: DrukArmyOrderFile[], said: OrderPrintGroups | undefined): FilesOfGroup[] {
  return (said?.lines ?? [])
    .flatMap((line) => line.groups.map((group) => ({ line, group })))
    .map(({ line, group }) => {
      const models = new Map(group.parts.flatMap((part) => part.files).map((model) => [model.drukarmy_file, model]));
      return {
        line,
        group,
        files: files.flatMap((file) => {
          const model = models.get(file.id);
          return model ? [{ file, model }] : [];
        }),
      };
    })
    .filter((one) => one.files.length > 0);
}

/**
 * The files of the request an order was made of: models that one project can hold stand together, with what is asked
 * of them all said once, what is made of them already, and the buttons; the rest one by one.
 */
export function OrderFiles({ order, files }: { order: Order; files: DrukArmyOrderFile[] }) {
  const { t } = useTranslation();
  const { data } = usePrintGroups(order.id, { enabled: true });
  const groups = byGroup(files, data);
  const grouped = new Set(groups.flatMap((one) => one.files.map(({ file }) => file.id)));
  const others = files.filter((file) => !grouped.has(file.id));
  const products = new Set(order.lines.map((line) => line.product_id));
  return (
    <>
      {groups.map(({ line, group, files: models }) => (
        <section key={group.key} data-testid={`drukarmy-group-${group.number}`} className="space-y-2 rounded-lg border border-bambu-dark-tertiary p-3">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <p className="min-w-[12rem] flex-1 text-sm text-white break-words"><GroupParams line={line} group={group} /></p>
            <GroupActions line={line} group={group} />
          </div>
          <FileList label={t('drukarmyOrder.files')}>
            {models.map(({ file, model }) => <ModelRow key={file.id} file={file} model={model} line={line} />)}
          </FileList>
          <GroupPlates group={group} />
        </section>
      ))}
      {others.length > 0 && (
        <div className="space-y-1">
          {groups.length > 0 && <p className="text-sm text-bambu-gray">{t('drukarmyOrder.otherFiles')}</p>}
          <FileList label={t(groups.length > 0 ? 'drukarmyOrder.otherFiles' : 'drukarmyOrder.files')}>
            {others.map((file) => <OtherRow key={file.id} file={file} productId={products.size === 1 ? [...products][0] : null} />)}
          </FileList>
        </div>
      )}
    </>
  );
}
