import { Printer } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../../contexts/AuthContext';
import { Card, CardContent, CardHeader } from '../../components/Card';
import { LabelDevicesSettings } from '../../components/settings/LabelDevicesSettings';
import { LabelTemplateEditor } from '../../components/labels/LabelTemplateEditor';
import { LabelSheetEditor } from '../../components/labels/LabelSheetEditor';

export function FilamentMarkingPage() {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  return (
    <div id="page-filament-marking" className="space-y-4">
          <Card id="card-label-designs">
            <CardContent>
              <LabelTemplateEditor />
            </CardContent>
          </Card>

          {/* ⚠️ Beside the designs, not inside them. A sheet is paper and says
              nothing about what goes in a cell — putting it in the design
              editor would suggest the two are bound, which is exactly the
              shape the model refuses. */}
          <Card id="card-label-sheets">
            <CardContent>
              <LabelSheetEditor />
            </CardContent>
          </Card>

          {/* Adopting a device decides that a machine in another room may
              receive our labels, so it stays admin-grade wherever it lives. */}
          {hasPermission('label_devices:manage') && (
            <Card id="card-label-devices">
              <CardHeader>
                <h2 className="text-base font-semibold text-white flex items-center gap-2">
                  <Printer className="w-4 h-4 text-bambu-green" />
                  {t('labelDevices.title')}
                </h2>
              </CardHeader>
              <CardContent>
                <LabelDevicesSettings />
              </CardContent>
            </Card>
          )}
        </div>
  );
}
