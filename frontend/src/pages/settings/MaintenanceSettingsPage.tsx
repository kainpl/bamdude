/**
 * Settings → Maintenance: everything maintenance is set up with, in one place —
 * the two switches (the reset dialog, «Extended maintenance»), the task types,
 * the per-printer intervals and, while «Extended maintenance» is on, the
 * downtime causes and the HMS codes that open no record. The task types and
 * intervals were the Maintenance page's «Settings» tab; the causes and codes
 * the downtime page's «Causes and HMS codes» tab.
 *
 * The switches are settings (saved with the page's draft, `settings:update`);
 * the editors below them keep their own rights (`maintenance:*`).
 */
import { useTranslation } from 'react-i18next';
import { Wrench } from 'lucide-react';
import { Card, CardContent } from '../../components/Card';
import { Toggle } from '../../components/Toggle';
import { MaintenanceIntervalSettings, MaintenanceTypesSettings } from '../../components/Maintenance/MaintenanceTypesSettings';
import { CausesEditor } from '../../components/downtime/CausesEditor';
import { HmsExclusionsEditor } from '../../components/downtime/HmsExclusionsEditor';
import { useAuth } from '../../contexts/AuthContext';
import { useSettingsDraft } from './settingsDraftContext';

export function MaintenanceSettingsPage() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { localSettings, updateSetting } = useSettingsDraft();
  const canChange = hasPermission('settings:update');
  const canReadMaintenance = hasPermission('maintenance:read');
  const extended = localSettings.extended_maintenance_enabled === true;

  return (
    <div id="page-maintenance" className="space-y-4">
      <Card id="card-maintenance-general">
        <CardContent className="space-y-4">
          <h2 className="text-lg font-semibold text-white flex items-center gap-2">
            <Wrench className="w-5 h-5 text-bambu-green" />
            {t('settings.maintenance.general')}
          </h2>
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className="text-sm font-medium text-white">{t('maintenance.confirmReset.label')}</p>
              <p className="text-xs text-bambu-gray mt-1">{t('maintenance.confirmReset.description')}</p>
            </div>
            <span data-hint={canChange ? undefined : t('settings.toast.noPermissionUpdate')}>
              <Toggle
                checked={localSettings.maintenance_confirm_reset !== false}
                onChange={(on) => updateSetting('maintenance_confirm_reset', on)}
                disabled={!canChange}
                label={t('maintenance.confirmReset.label')}
              />
            </span>
          </div>
          {/* The downtime journal and the spare-parts stock: the menu, their routes and the badge read it. */}
          <div className="flex items-start justify-between gap-4">
            <div>
              <p className="text-sm font-medium text-white">{t('maintenance.extendedMaintenance.label')}</p>
              <p className="text-xs text-bambu-gray mt-1">{t('maintenance.extendedMaintenance.description')}</p>
            </div>
            <span data-hint={canChange ? undefined : t('settings.toast.noPermissionUpdate')}>
              <Toggle
                checked={extended}
                onChange={(on) => updateSetting('extended_maintenance_enabled', on)}
                disabled={!canChange}
                label={t('maintenance.extendedMaintenance.label')}
              />
            </span>
          </div>
        </CardContent>
      </Card>

      {canReadMaintenance && (
        <>
          <section id="card-maintenance-types">
            <MaintenanceTypesSettings />
          </section>
          <section id="card-maintenance-intervals">
            <MaintenanceIntervalSettings />
          </section>
          {extended && (
            <>
              <div id="card-downtime-causes">
                <CausesEditor />
              </div>
              <div id="card-downtime-hms">
                <HmsExclusionsEditor />
              </div>
            </>
          )}
        </>
      )}
    </div>
  );
}
