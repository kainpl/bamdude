import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../i18n';
import SlicerSettingsPanel from '../../components/SlicerSettingsPanel';
import type { ProcessSchema, ProcessUiTree, SettingValue } from '../../types/slicerSettings';
import type { SlicerKind } from '../../hooks/useSlicerHealth';
import orcaSchema from '../../data/slicer/orcaslicer/process-schema.json';
import orcaTree from '../../data/slicer/orcaslicer/process-ui-tree.json';
import orcaUk from '../../data/slicer/orcaslicer/process-uk.json';
import studioSchema from '../../data/slicer/bambu_studio/process-schema.json';
import studioTree from '../../data/slicer/bambu_studio/process-ui-tree.json';
import studioUk from '../../data/slicer/bambu_studio/process-uk.json';

afterEach(async () => { await act(() => i18n.changeLanguage('en')); });

const schema = orcaSchema as unknown as ProcessSchema;
const translations: Record<string, string> = orcaUk;
const studio: Record<string, string> = studioUk;

function Harness({ onChange, slicer = 'orcaslicer', initial = {} }: {
  onChange: (values: Record<string, SettingValue>) => void;
  slicer?: SlicerKind;
  initial?: Record<string, SettingValue>;
}) {
  const [values, setValues] = useState<Record<string, SettingValue>>(initial);
  return <SlicerSettingsPanel slicer={slicer} values={values} onChange={(next) => {
    setValues(next);
    onChange(next);
  }} />;
}

describe.each([
  ['OrcaSlicer', orcaSchema, orcaTree, orcaUk],
  ['Bambu Studio', studioSchema, studioTree, studioUk],
] as const)('%s parameter translations', (_name, rawSchema, rawTree, rawUk) => {
  it('covers every page, group and visible label, tooltip, unit and choice of its process tab', () => {
    const options = rawSchema as unknown as ProcessSchema;
    const pages = rawTree as unknown as ProcessUiTree;
    const uk: Record<string, string> = rawUk;
    for (const page of pages) {
      expect(uk[page.page], page.page).toBeTruthy();
      for (const group of page.groups) {
        expect(uk[group.group], group.group).toBeTruthy();
        for (const key of group.options) {
          const option = options[key];
          for (const text of [option.label, option.tooltip, option.sidetext, ...(option.enum_labels ?? [])]) {
            if (text) expect(uk[text], `${key}: ${text}`).toBeTruthy();
          }
        }
      }
    }
  });
});

describe('OrcaSlicer parameter translations in the panel', () => {
  it('renders Ukrainian headings, labels, tooltips, units and enum text while submitting raw enum values', async () => {
    await act(() => i18n.changeLanguage('uk'));
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const layer = await screen.findByLabelText('Висота шару');
    expect(screen.getByRole('button', { name: 'Якість' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Міцність' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Експертний' }));
    expect(screen.getByText('Ширина лінії')).toBeInTheDocument();
    const row = layer.closest('.group')!;
    expect(row).toHaveAttribute('data-hint', translations[schema.layer_height.tooltip!]);
    expect(within(row as HTMLElement).getByText('мм')).toBeInTheDocument();
    const seam = screen.getByLabelText('Розташування шва');
    expect(within(seam).getByRole('option', { name: 'Вирівняне' })).toHaveValue('aligned');
    fireEvent.change(seam, { target: { value: 'random' } });
    expect(onChange).toHaveBeenLastCalledWith({ seam_position: 'random' });
    // Expert renders the whole Quality page; measured at 6.2s beside lint/tsc.
  }, 20_000);

  it("speaks Bambu Studio's own Ukrainian for a Studio slice, not OrcaSlicer's", async () => {
    // The two catalogues name things differently: Studio's prime tower is a
    // «Підставка для очищення форсунки», OrcaSlicer's a «Підготовча вежа».
    await act(() => i18n.changeLanguage('uk'));
    render(<Harness onChange={vi.fn()} slicer="bambu_studio" />);
    await screen.findByLabelText('Висота шару');
    expect(screen.getByRole('button', { name: 'Інші' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Інші' }));
    expect(screen.getByText(studio['Prime tower'])).toBeInTheDocument();
    expect(studio['Prime tower']).not.toBe(translations['Prime tower']);
  });

  it('keeps edited values and the same control when switching languages', async () => {
    await act(() => i18n.changeLanguage('en'));
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const layer = await screen.findByLabelText('Layer height');
    fireEvent.change(layer, { target: { value: '0.28' } });
    expect(onChange).toHaveBeenLastCalledWith({ layer_height: '0.28' });
    const calls = onChange.mock.calls.length;
    await act(() => i18n.changeLanguage('uk'));
    expect(await screen.findByLabelText(/^Висота шару/)).toBe(layer);
    expect(layer).toHaveValue(0.28);
    await act(() => i18n.changeLanguage('en'));
    expect(screen.getByLabelText(/^Layer height/)).toBe(layer);
    expect(layer).toHaveValue(0.28);
    expect(onChange).toHaveBeenCalledTimes(calls);
  });

  it('searches Ukrainian labels and enum text as well as original English setting keys', async () => {
    await act(() => i18n.changeLanguage('uk'));
    render(<Harness onChange={vi.fn()} />);
    await screen.findByLabelText('Висота шару');
    const search = screen.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'Висота шару' } });
    expect(screen.getByLabelText('Висота шару')).toBeInTheDocument();
    fireEvent.change(search, { target: { value: 'layer_height' } });
    expect(screen.getByLabelText('Висота шару')).toBeInTheDocument();
    fireEvent.change(search, { target: { value: 'Гіроїд' } });
    await waitFor(() => expect(screen.getByRole('option', { name: 'Гіроїд' })).toHaveValue('gyroid'));
  });

  it('distinguishes lattice angles and translates prose containing a literal function name', async () => {
    await act(() => i18n.changeLanguage('uk'));
    // The lattice angles show only for the Lateral Lattice pattern and the
    // fuzzy-skin mode only with fuzzy skin on, as in OrcaSlicer.
    render(<Harness onChange={vi.fn()} initial={{ sparse_infill_pattern: 'lateral-lattice', fuzzy_skin: 'external' }} />);
    await screen.findByLabelText('Висота шару');
    fireEvent.click(screen.getByRole('button', { name: 'Розширений' }));
    const search = screen.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'lateral_lattice_angle' } });
    expect(screen.getByLabelText('Кут решітки 1').id).toContain('lateral_lattice_angle_1');
    expect(screen.getByLabelText('Кут решітки 2').id).toContain('lateral_lattice_angle_2');
    fireEvent.change(search, { target: { value: 'fuzzy_skin_mode' } });
    const field = screen.getByLabelText(translations[schema.fuzzy_skin_mode.label]);
    expect(field.closest('.group')).toHaveAttribute('data-hint', translations[schema.fuzzy_skin_mode.tooltip!]);
    expect(field.closest('.group')?.getAttribute('data-hint')).toContain('Режим створення шорсткої поверхні');
    expect(field.closest('.group')?.getAttribute('data-hint')).toContain('Flow::spacing()');
  });
});
