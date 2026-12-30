import { useTranslation } from 'react-i18next';

import type { LinePrintGroups, PrintGroup } from '../../../api/client';
import { isAnyInfill } from '../../library/orderAssembly';
import { useParamWords, type ParamKey } from '../../products/detail/paramWords';

type Said = NonNullable<PrintGroup['params']>;
/** What is asked, of a group or of one file. */
type Asked = Pick<PrintGroup, 'params' | 'infill_unread'>;

/** What is asked of a group's parts, in words. */
export function useGroupWords() {
  const { t, i18n } = useTranslation();
  const words = useParamWords();
  const anyOf = (names: string[]) => new Intl.ListFormat(i18n.language, { type: 'disjunction' }).format(names);

  /** What the slicer is set to: only what was said and read. */
  const settings = (said: Said): string[] => {
    const { layer_height: layer, wall_loops: walls, top_layers: top, bottom_layers: bottom, infill_percent: infill, supports } = said;
    const shells =
      top !== null && bottom !== null
        ? [t('prepare.shells', { top, bottom })]
        : [top !== null && words.fact('top_layers', top), bottom !== null && words.fact('bottom_layers', bottom)];
    return [
      layer !== null && t('products.partParams.mm', { value: layer }),
      walls !== null && t('products.partParams.wallCount', { count: walls }),
      ...shells,
      infill !== null && t('products.partParams.infillPercent', { value: infill }),
      supports !== null && t(supports ? 'prepare.supports' : 'prepare.noSupports'),
    ].filter((fact) => fact !== false);
  };

  /** What the filament, the nozzle and the colour may be; a line's own material comes before the parts' ones. */
  const stock = (said: Said | null, line: LinePrintGroups, materialSaid = false): string[] => {
    const own = line.material !== null ? (materialSaid ? [] : [line.material]) : null;
    const materials = own ?? said?.materials ?? [];
    return [
      materials.length > 0 && anyOf(materials),
      said?.nozzles && said.nozzles.length > 0 && t('prepare.nozzle', { sizes: anyOf(said.nozzles) }),
      said?.color && words.fact('color', said.color),
    ].filter((fact): fact is string => Boolean(fact));
  };

  const infillType = (word: string) => words.fact('infill_type', word);

  /** What was said and nobody could read. */
  const unread = ({ params, infill_unread }: Asked): string[] => [
    ...Object.entries(params?.unread ?? {}).map(([name, text]) => words.fact(name as ParamKey, text)),
    ...(infill_unread ? [t('prepare.infillUnread')] : []),
  ];

  return {
    infillType,
    settings,
    stock,
    unread,
    /** All of it, in one line; `any` infill asks for nothing. */
    all: (group: Asked, line: LinePrintGroups, materialSaid = false): string[] => {
      const said = group.params;
      const type = said?.infill_type;
      return [
        ...(said ? settings(said) : []),
        ...(type && !isAnyInfill(type) ? [infillType(type)] : []),
        ...stock(said, line, materialSaid),
        ...unread(group),
      ];
    },
  };
}
