import type { useTranslation } from 'react-i18next';

type TFunction = ReturnType<typeof useTranslation>['t'];

const CLASS_KEYS: Record<string, string> = {
  Standard: 'standard',
  'High Flow': 'highFlow',
  'TPU High Flow': 'tpuHighFlow',
  TPU285: 'tpu285',
  'E3D High Flow': 'e3dHighFlow',
};

/** A flow class's name as the dialog says it; a name it does not know is said as it came. */
export function flowLabel(t: TFunction, name: string): string {
  const key = CLASS_KEYS[name];
  return key ? t(`slice.nozzles.class.${key}`) : name;
}
