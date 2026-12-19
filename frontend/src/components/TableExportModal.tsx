import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import type { TableExportOptions } from '../api/client';
import { startNativeDownload } from '../utils/nativeDownload';
import { Button } from './Button';
import { Modal } from './Modal';
import { Select } from './Select';

// The chosen file outlives the dialog — the same spreadsheet takes the next
// export too. The key is the spool export's, so its saved locale carries over.
const OPTIONS_KEY = 'bamdude-csv-export-options';

const DEFAULTS: TableExportOptions = { format: 'csv', encoding: 'utf-8', delimiter: 'comma', decimal: 'dot' };

const ALLOWED: { [K in keyof TableExportOptions]: readonly TableExportOptions[K][] } = {
  format: ['csv', 'xlsx'],
  encoding: ['utf-8', 'utf-8-bom'],
  delimiter: ['comma', 'semicolon', 'tab'],
  decimal: ['dot', 'comma'],
};

function pick<K extends keyof TableExportOptions>(stored: Record<string, unknown>, key: K): TableExportOptions[K] {
  const value = ALLOWED[key].find((v) => v === stored[key]);
  return value ?? DEFAULTS[key];
}

/** The remembered choice, value by value: one this dialog does not offer is its default. */
function loadOptions(): TableExportOptions {
  try {
    const stored: unknown = JSON.parse(localStorage.getItem(OPTIONS_KEY) ?? 'null');
    if (stored && typeof stored === 'object') {
      const s = stored as Record<string, unknown>;
      return { format: pick(s, 'format'), encoding: pick(s, 'encoding'), delimiter: pick(s, 'delimiter'), decimal: pick(s, 'decimal') };
    }
  } catch { /* an unreadable entry is no choice */ }
  return DEFAULTS;
}

function saveOptions(value: TableExportOptions) {
  try {
    localStorage.setItem(OPTIONS_KEY, JSON.stringify(value));
  } catch { /* storage full or disabled: the choice lasts this dialog */ }
}

function OptionSelect({ label, value, choices, onChange }: {
  label: string;
  value: string;
  choices: { value: string; label: string }[];
  onChange: (v: string) => void;
}) {
  return (
    <label className="flex flex-col gap-1 text-xs text-bambu-gray min-w-[9rem] flex-1">
      {label}
      <Select size="sm" value={value} onChange={(e) => onChange(e.target.value)}>
        {choices.map((c) => (
          <option key={c.value} value={c.value}>{c.label}</option>
        ))}
      </Select>
    </label>
  );
}

/**
 * The one export dialog of a list (archive, spools): CSV or Excel, and for CSV
 * its locale — a European spreadsheet wants ';' cells and ',' decimals, and
 * Windows Excel needs the BOM to read UTF-8.
 *
 * The server makes the file; the page asks it for a one-time link
 * (`createLink`) and the browser saves the file itself (`startNativeDownload`)
 * — the download never passes through a Blob of ours.
 */
export function TableExportModal({ title, hint, onClose, createLink }: {
  title: string;
  hint: string;
  onClose: () => void;
  createLink: (options: TableExportOptions) => Promise<{ url: string }>;
}) {
  const { t } = useTranslation();
  const [options, setOptions] = useState<TableExportOptions>(loadOptions);
  const [exporting, setExporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const setOption = (patch: Partial<TableExportOptions>) => {
    const next = { ...options, ...patch };
    setOptions(next);
    saveOptions(next);
  };

  const handleExport = async () => {
    setExporting(true);
    setError(null);
    try {
      const { url } = await createLink(options);
      startNativeDownload(url);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('common.tableExport.failed'));
      setExporting(false);
    }
  };

  return (
    <Modal onClose={onClose} title={title} size="md">
      <div className="p-4 space-y-4">
        <p className="text-xs text-bambu-gray">{hint}</p>
        <div className="flex flex-wrap gap-3">
          <OptionSelect
            label={t('common.tableExport.format')}
            value={options.format}
            choices={[
              { value: 'csv', label: t('common.tableExport.formatCsv') },
              { value: 'xlsx', label: t('common.tableExport.formatXlsx') },
            ]}
            onChange={(v) => setOption({ format: v as TableExportOptions['format'] })}
          />
        </div>
        {options.format === 'csv' && (
          <div className="flex flex-wrap gap-3">
            <OptionSelect
              label={t('common.tableExport.encoding')}
              value={options.encoding}
              choices={[
                { value: 'utf-8', label: 'UTF-8' },
                { value: 'utf-8-bom', label: t('common.tableExport.utf8Bom') },
              ]}
              onChange={(v) => setOption({ encoding: v as TableExportOptions['encoding'] })}
            />
            <OptionSelect
              label={t('common.tableExport.delimiter')}
              value={options.delimiter}
              choices={[
                { value: 'comma', label: t('common.tableExport.comma') },
                { value: 'semicolon', label: t('common.tableExport.semicolon') },
                { value: 'tab', label: t('common.tableExport.tab') },
              ]}
              onChange={(v) => setOption({ delimiter: v as TableExportOptions['delimiter'] })}
            />
            <OptionSelect
              label={t('common.tableExport.decimal')}
              value={options.decimal}
              choices={[
                { value: 'dot', label: t('common.tableExport.dot') },
                { value: 'comma', label: t('common.tableExport.comma') },
              ]}
              onChange={(v) => setOption({ decimal: v as TableExportOptions['decimal'] })}
            />
          </div>
        )}
        {error && <p className="text-sm text-red-700 dark:text-red-300 break-words">{error}</p>}
      </div>
      <div className="p-4 border-t border-bambu-dark-tertiary flex justify-end gap-2">
        <Button variant="secondary" onClick={onClose} disabled={exporting}>
          {t('common.cancel')}
        </Button>
        <Button onClick={handleExport} disabled={exporting}>
          {exporting ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : null}
          {t('common.tableExport.export')}
        </Button>
      </div>
    </Modal>
  );
}
