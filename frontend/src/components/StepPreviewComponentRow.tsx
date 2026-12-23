import { useTranslation } from 'react-i18next';
import type { StepPreviewState } from '../api/client';
import { stepIsProblem } from './system-info/attention';
import { Code, ServiceRow } from './system-info/parts';

const BUNDLES = new Set(['installed', 'missing', 'unsupported', 'unknown']);
const CHOICES = new Set(['enabled', 'disabled', 'none']);

/**
 * The STEP component's row on the Information page (spec stage C R11): what the receipt says — "installed", never
 * that it works, which only `install/step-preview.sh status` proves — and, on a native install alone, the
 * administrator's choice and the commands that enable and check it. Docker and the Windows installer ship the
 * component themselves, so they get the state only.
 */
export function StepPreviewComponentRow({ state }: { state: StepPreviewState }) {
  const { t } = useTranslation();
  const native = state.install_kind === 'native';
  const choice = CHOICES.has(state.choice) ? state.choice : 'none';
  const bundle = BUNDLES.has(state.bundle)
    ? t(`system.stepPreview.bundle.${state.bundle}`)
    : t('system.stepPreview.bundle.other', { reason: state.bundle });
  const tone = state.bundle === 'installed' ? 'ok' : native && choice !== 'enabled' ? 'idle' : 'warn';
  return (
    <ServiceRow
      name={t('system.stepPreview.title')}
      summary={t('system.stepPreview.summary')}
      tone={tone}
      state={bundle}
      problem={stepIsProblem(state)}
    >
      <p>{t('system.stepPreview.scope')}</p>
      {native && (
        <>
          <p>{t(`system.stepPreview.choice.${choice}`)}</p>
          <p>{t('system.stepPreview.enable')} <Code>install/step-preview.sh enable</Code></p>
          <p>{t('system.stepPreview.check')} <Code>install/step-preview.sh status</Code></p>
        </>
      )}
    </ServiceRow>
  );
}
