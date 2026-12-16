/**
 * The words the Slice dialog says a value of the slicer's settings with: why
 * one is not sent, and which combination the slicer refuses. One home for the
 * settings panel and the dialog's own list of the file's settings, so both say
 * the same thing of the same value.
 */
import type { ProcessSchema, SettingValue } from '../types/slicerSettings';
import type { DesignRefusal, NotTaken } from './slicerSettings';
import type { Conflict } from './slicerValidate';

type Translate = (key: string, options?: Record<string, unknown>) => string;

/** Why a value of the panel is not sent, in the reader's words. */
export function notTakenText(t: Translate, refusal: NotTaken, value: string): string {
  if (refusal.reason === 'meaning') return t('slicerSettings.valueMeansOther', { value });
  if (refusal.reason === 'range') {
    const { min, max, minExclusive } = refusal;
    if (minExclusive && min !== undefined) {
      return max !== undefined
        ? t('slicerSettings.valueAboveUpTo', { value, min, max })
        : t('slicerSettings.valueAbove', { value, min });
    }
    if (min !== undefined && max !== undefined) return t('slicerSettings.valueOutOfRange', { value, min, max });
    if (min !== undefined) return t('slicerSettings.valueBelowMin', { value, min });
    if (max !== undefined) return t('slicerSettings.valueAboveMax', { value, max });
  }
  return t('slicerSettings.valueNotTaken', { value });
}

/** Why a value of the file's own settings is not sent, in the reader's words. */
export function designRefusalText(t: Translate, refusal: DesignRefusal, value: string): string {
  switch (refusal.reason) {
    case 'program':
      return t('slicerSettings.fileValueProgram');
    case 'absent':
      return t('slicerSettings.fileValueAbsent', { value });
    case 'origin':
      return t('slicerSettings.fileValueOrigin', { value });
    case 'meaning':
      return t('slicerSettings.fileValueMeansOther', { value });
    default:
      return notTakenText(t, refusal, value);
  }
}

/** A value as a sentence names it: a switch as on or off, a list as its items. */
function valueWords(t: Translate, value: SettingValue | undefined): string {
  if (value === undefined) return '';
  if (typeof value === 'boolean') return value ? t('slicerSettings.conflict.on') : t('slicerSettings.conflict.off');
  return Array.isArray(value) ? value.map(String).join(', ') : String(value);
}

/**
 * What the slicer refuses of a combination, in the reader's words. `label`
 * names an option as the panel shows it; a choice is named by its label.
 */
export function conflictText(
  t: Translate,
  conflict: Conflict,
  label: (key: string) => string,
  choice: (key: string, value: string) => string,
): string {
  switch (conflict.kind) {
    case 'requires':
      return t('slicerSettings.conflict.requires', {
        when: label(conflict.when),
        needs: conflict.needs
          .map((n) =>
            n.value === undefined
              ? t('slicerSettings.conflict.otherValue', { option: label(n.key) })
              : `${label(n.key)} ${valueWords(t, n.value)}`,
          )
          .join(', '),
      });
    case 'full_density_pattern':
      return t('slicerSettings.conflict.fullDensity', {
        density: label(conflict.keys[0]),
        pattern: choice(conflict.keys[1], conflict.pattern),
      });
    case 'line_width':
      return conflict.smallest
        ? t('slicerSettings.conflict.lineWidthSmallest', { option: label(conflict.keys[0]), nozzle: conflict.nozzle })
        : t('slicerSettings.conflict.lineWidth', {
            option: label(conflict.keys[0]),
            nozzle: conflict.nozzle,
            max: conflict.max,
          });
    case 'layer_nozzle':
      return t('slicerSettings.conflict.layerNozzle', { option: label(conflict.keys[0]), nozzle: conflict.nozzle });
    case 'line_width_layer':
      return t('slicerSettings.conflict.lineWidthLayer', {
        layer: label(conflict.keys[0]),
        height: conflict.layer,
        widths: conflict.widths.map(label).join(', '),
      });
    case 'bridge_layer':
      return t('slicerSettings.conflict.bridgeLayer', {
        option: label(conflict.keys[0]),
        layer: label(conflict.keys[1]),
        height: conflict.layer,
        thick: label(conflict.thick[0]),
        thickInternal: label(conflict.thick[1]),
      });
    case 'organic_tree':
      return conflict.check === 'branch_tip'
        ? t('slicerSettings.conflict.organicBranchTip', { option: label(conflict.keys[0]), tip: label(conflict.keys[1]) })
        : conflict.check === 'branch'
          ? t('slicerSettings.conflict.organicBranch', {
              option: label(conflict.keys[0]),
              min: conflict.min,
              times: conflict.times,
            })
          : t('slicerSettings.conflict.organicTip', { option: label(conflict.keys[0]), min: conflict.min });
  }
}

/**
 * Labels of ours for options the slicer defines with no label of its own and
 * that a notice can name (`validate` names them): Bambu Studio and OrcaSlicer
 * both comment out `enforce_support_layers`' label. Every key a committed check
 * names has the slicer's label or one here (`slicerValidate.test.ts`).
 */
const OWN_LABELS: Record<string, (t: Translate) => string> = {
  enforce_support_layers: (t) => t('slicerSettings.ownLabel.enforceSupportLayers'),
};

/** The keys `optionLabel` names in words of ours. */
export const OWN_LABEL_KEYS: readonly string[] = Object.keys(OWN_LABELS);

/** An option's label: the slicer's, else ours, else its key. */
export function optionLabel(t: Translate, schema: ProcessSchema, key: string, localize: (s: string) => string): string {
  const label = schema[key]?.label;
  if (label) return localize(label);
  const own = OWN_LABELS[key];
  return own ? own(t) : key;
}

/** The label of a choice of an option, as the slicer names it. */
export function choiceLabel(schema: ProcessSchema, key: string, value: string, localize: (s: string) => string): string {
  const option = schema[key];
  const index = option?.enum_values?.indexOf(value) ?? -1;
  const text = index >= 0 ? option?.enum_labels?.[index] : undefined;
  return text ? localize(text) : value;
}
