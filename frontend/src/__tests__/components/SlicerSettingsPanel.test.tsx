import { describe, it, expect, vi } from 'vitest';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';

import { render } from '../utils';
import SlicerSettingsPanel, { type FilamentChoice } from '../../components/SlicerSettingsPanel';
import type { SettingValue } from '../../types/slicerSettings';
import type { DesignOverride } from '../../types/plates';
import type { SlicerPresetValuesReason } from '../../api/client';
import type { SlicerKind } from '../../hooks/useSlicerHealth';
import { useSlicerProcessData } from '../../lib/slicerProcessData';
import { overridesToSend, setUnderAfter } from '../../lib/slicerSettings';

/**
 * The panel is a controlled component: it renders from the `values` prop and
 * reports edits upward. Driving it with a bare spy would leave every input
 * frozen at its initial value, so the harness holds state the way SliceModal
 * does and forwards each call to the spy for assertions – with what the
 * dialog would send of it (`overridesToSend`, the slicer's own schema against
 * the preset's values), the way SliceModal works it out.
 */
function Harness({
  slicer,
  initial,
  initialSetUnder,
  onChange,
  sourceOverrides,
  initialSelected,
  filamentChoices,
  presetValues,
  presetValuesResolved,
  presetValuesReason,
  sourceSlicer,
  nozzleDiameters,
  primaryNozzle,
}: {
  slicer: SlicerKind;
  initial: Record<string, SettingValue>;
  initialSetUnder?: Record<string, SlicerKind>;
  onChange: (v: Record<string, SettingValue>, s: Record<string, string | string[]>, changed?: string) => void;
  sourceOverrides?: DesignOverride[];
  initialSelected?: string[];
  filamentChoices?: FilamentChoice[];
  presetValues?: Record<string, SettingValue>;
  presetValuesResolved?: boolean;
  presetValuesReason?: SlicerPresetValuesReason;
  sourceSlicer?: SlicerKind | null;
  nozzleDiameters?: number[];
  primaryNozzle?: number;
}) {
  const [values, setValues] = useState(initial);
  const [setUnder, setSetUnder] = useState<Record<string, SlicerKind>>(initialSetUnder ?? {});
  const [selected, setSelected] = useState(new Set(initialSelected ?? []));
  const { data } = useSlicerProcessData(slicer);
  return (
    <SlicerSettingsPanel
      slicer={slicer}
      values={values}
      valuesSetUnder={setUnder}
      onChange={(v, changed) => {
        const nextSetUnder = setUnderAfter(setUnder, values, v, slicer, changed);
        setSetUnder(nextSetUnder);
        setValues(v);
        onChange(v, data ? overridesToSend(v, data.schema, presetValues, { slicer, setUnder: nextSetUnder }) : {}, changed);
      }}
      filamentChoices={filamentChoices}
      presetValues={presetValues}
      presetValuesResolved={presetValuesResolved}
      presetValuesReason={presetValuesReason}
      sourceOverrides={sourceOverrides}
      sourceSelected={selected}
      sourceSlicer={sourceSlicer}
      nozzleDiameters={nozzleDiameters}
      primaryNozzle={primaryNozzle}
      onToggleSource={(key, on) =>
        setSelected((prev) => {
          const next = new Set(prev);
          if (on) next.add(key);
          else next.delete(key);
          return next;
        })
      }
    />
  );
}

/** Renders the panel and waits for its dynamically imported metadata. */
async function renderPanel(
  initial: Record<string, SettingValue> = {},
  extra: {
    sourceOverrides?: DesignOverride[];
    initialSelected?: string[];
    filamentChoices?: FilamentChoice[];
    presetValues?: Record<string, SettingValue>;
    presetValuesResolved?: boolean;
    presetValuesReason?: SlicerPresetValuesReason;
    slicer?: SlicerKind;
    initialSetUnder?: Record<string, SlicerKind>;
    sourceSlicer?: SlicerKind | null;
    nozzleDiameters?: number[];
    primaryNozzle?: number;
  } = {},
) {
  const onChange = vi.fn();
  render(<Harness initial={initial} onChange={onChange} slicer="orcaslicer" {...extra} />);
  await waitFor(() => expect(screen.getByPlaceholderText('Search settings')).toBeInTheDocument());
  return { onChange };
}

/**
 * Brings one option on screen regardless of which page or visibility tier it
 * belongs to. Searching spans every page, which is how a user would reach a
 * setting they know the name of.
 */
async function showOption(user: ReturnType<typeof userEvent.setup>, label: string, search: string) {
  await user.click(screen.getByRole('button', { name: 'Expert' }));
  const box = screen.getByPlaceholderText('Search settings');
  await user.clear(box);
  await user.type(box, search);
  return waitFor(() => screen.getByLabelText(new RegExp(`^${label}`)));
}

describe('SlicerSettingsPanel', () => {
  it('opens on the first page of the slicer parameter tree', async () => {
    await renderPanel();
    expect(screen.getByRole('button', { name: 'Quality' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Strength' })).toBeInTheDocument();
    expect(screen.getByLabelText(/^Layer height/)).toBeInTheDocument();
  });

  it('reveals more options as the visibility tier widens', async () => {
    const user = userEvent.setup();
    await renderPanel();

    // "Slice gap closing radius" is an advanced-tier Quality option.
    expect(screen.queryByLabelText(/^Slice gap closing radius/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    await waitFor(() => expect(screen.getByLabelText(/^Slice gap closing radius/)).toBeInTheDocument());
    // ⚠️ Its own timeout, and only this one. Widening the tier re-renders the
    // whole option set, and typing through userEvent on that many fields fits
    // the default 5s when this file runs alone but not inside the full
    // suite — measured, twice. A global bump would hide a real hang elsewhere.
  }, 20_000);

  it('searches across every page rather than only the open one', async () => {
    const user = userEvent.setup();
    await renderPanel();

    // Enable support lives on the Support page, not the Quality page shown.
    await user.type(screen.getByPlaceholderText('Search settings'), 'enable support');
    await waitFor(() => expect(screen.getByLabelText(/^Enable support/)).toBeInTheDocument());
  });

  it('sends an edit serialised the way a process preset stores it', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel();

    const input = screen.getByLabelText(/^Layer height/);
    await user.clear(input);
    await user.type(input, '0.16');

    await waitFor(() => {
      const [values, serialized] = onChange.mock.calls.at(-1)!;
      expect(values.layer_height).toBe('0.16');
      expect(serialized.layer_height).toBe('0.16');
    });
  });

  it('puts the percent sign back on a percent option', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel();

    const input = await showOption(user, 'Sparse infill density', 'sparse infill density');
    await user.clear(input);
    await user.type(input, '35');

    // "35" and "35%" are different values to the slicer; the schema decides.
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized.sparse_infill_density).toBe('35%');
    });
  });

  it('sends nothing for a value that equals the preset default', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel();

    // wall_loops defaults to 2 — typing it back is not an override.
    const input = await showOption(user, 'Wall loops', 'wall loops');
    await user.clear(input);
    await user.type(input, '2');

    await waitFor(() => {
      const [values, serialized] = onChange.mock.calls.at(-1)!;
      expect(values.wall_loops).toBe('2');
      expect(serialized).not.toHaveProperty('wall_loops');
    });
  });

  it('hides an option the slicer hides at the current settings', async () => {
    // sparse_infill_density at 0 turns off have_infill, and
    // toggle_line("sparse_infill_pattern", have_infill) hides the pattern's
    // line — the same rule the desktop slicer applies.
    const user = userEvent.setup();
    await renderPanel({ sparse_infill_density: '0%' });
    await user.click(screen.getByRole('button', { name: 'Expert' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'sparse_infill_pattern');
    await waitFor(() => expect(screen.queryByLabelText(/^Sparse infill pattern/)).not.toBeInTheDocument());
  });

  it('shows a hidden option, greyed, while it carries a value typed here', async () => {
    const user = userEvent.setup();
    await renderPanel({ sparse_infill_density: '0%', sparse_infill_pattern: 'gyroid' });
    const pattern = await showOption(user, 'Sparse infill pattern', 'sparse infill pattern');
    expect(pattern).toBeDisabled();
    expect(pattern).toHaveValue('gyroid');
  });

  it('keeps an option editable while infill is on', async () => {
    const user = userEvent.setup();
    await renderPanel({ sparse_infill_density: '15%' });
    const pattern = await showOption(user, 'Sparse infill pattern', 'sparse infill pattern');
    expect(pattern).not.toBeDisabled();
  });

  it('lets a field be emptied without snapping back to the default', async () => {
    // Regression: dropping the key on an empty input made the control fall
    // straight back to the preset default, so clearing a value to retype it
    // appended to the old one ("0.2" + "0.16" = "0.2016").
    const user = userEvent.setup();
    await renderPanel();

    const input = screen.getByLabelText(/^Layer height/);
    await user.clear(input);
    expect(input).toHaveValue(null);
  });

  it('lets a free-text field be emptied too', async () => {
    // coFloatOrPercent / coString / vector options render as text rather than
    // number inputs, and the same drop-the-key-on-empty bug lived on that
    // branch after the number branch was fixed.
    const user = userEvent.setup();
    await renderPanel();

    const input = await showOption(user, 'Default', 'line_width');
    await user.clear(input);
    expect(input).toHaveValue('');
  });

  it('clears every override from the header reset', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ layer_height: '0.16' });

    await user.click(await screen.findByRole('button', { name: /Reset 1/ }));

    const [values, serialized] = onChange.mock.calls.at(-1)!;
    expect(values).toEqual({});
    expect(serialized).toEqual({});
  });

  it('reverts a single option without touching the others', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ layer_height: '0.16', wall_loops: 4 });

    const row = screen.getByLabelText(/^Layer height/).closest('div.group') as HTMLElement;
    await user.click(within(row).getByRole('button', { name: 'Reset to default' }));

    const [values] = onChange.mock.calls.at(-1)!;
    expect(values).not.toHaveProperty('layer_height');
    expect(values.wall_loops).toBe(4);
  });
});

describe('SlicerSettingsPanel – search', () => {
  it('treats underscores and spaces alike so a key can be typed naturally', async () => {
    // outer_wall_speed's label is only "Outer wall" — the Speed page supplies
    // the rest — so the key is the only place the full phrase appears.
    const user = userEvent.setup();
    await renderPanel();
    await user.click(screen.getByRole('button', { name: 'Expert' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'outer wall speed');
    await waitFor(() => expect(screen.getByLabelText(/^Outer wall/)).toBeInTheDocument());
  });

  it('matches a page or group name, not just option labels', async () => {
    const user = userEvent.setup();
    await renderPanel();
    await user.click(screen.getByRole('button', { name: 'Expert' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'ironing');
    await waitFor(() => expect(screen.getByLabelText(/^Ironing type/)).toBeInTheDocument());
  });
});

describe("SlicerSettingsPanel – the source file's own settings", () => {
  const sourceOverrides: DesignOverride[] = [
    { key: 'wall_loops', value: '5', printer_coupled: false },
    { key: 'outer_wall_speed', value: '200', printer_coupled: true },
    // A key the vendored schema has no entry for. It still applies, so it must
    // not silently vanish from a panel that claims to show what will be used.
    { key: 'some_unlisted_key', value: '7', printer_coupled: false },
  ];

  it("shows the designer's value against the option once switched on", async () => {
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides, initialSelected: ['wall_loops'] });
    const input = await showOption(user, 'Wall loops', 'wall loops');
    expect(input).toHaveValue(5);
    expect(screen.getByText('from file')).toBeInTheDocument();
  });

  it('falls back to the preset value when it is switched off', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides, initialSelected: [] });
    // wall_loops defaults to 2 in the schema.
    const input = await showOption(user, 'Wall loops', 'wall loops');
    expect(input).toHaveValue(2);
  });

  it("puts the file's tick before the control it qualifies", async () => {
    // A checkbox that gates a field belongs ahead of it. It used to render
    // after the unit, out at the row's right edge, reading as unrelated.
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides, initialSelected: ['wall_loops'] });
    const control = await showOption(user, 'Wall loops', 'wall loops');

    const row = control.closest('div.group') as HTMLElement;
    const tick = within(row).getByRole('checkbox');
    const controlFollowsTick = tick.compareDocumentPosition(control) & Node.DOCUMENT_POSITION_FOLLOWING;
    expect(controlFollowsTick).toBeTruthy();
  });

  it('flags a machine-coupled setting rather than applying it quietly', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides, initialSelected: ['wall_loops'] });
    await user.click(screen.getByRole('button', { name: 'Expert' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'outer wall speed');
    await waitFor(() => expect(screen.getByText("designer's printer")).toBeInTheDocument());
  });

  it('lists source settings the schema has no entry for', async () => {
    await renderPanel({}, { sourceOverrides, initialSelected: ['some_unlisted_key'] });
    await waitFor(() => expect(screen.getByText('Other settings from this file')).toBeInTheDocument());
    expect(screen.getByText('some_unlisted_key')).toBeInTheDocument();
    expect(screen.getByText('7')).toBeInTheDocument();
  });

  it('keeps a typed value ahead of the file\'s', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({}, { sourceOverrides, initialSelected: ['wall_loops'] });

    const input = await showOption(user, 'Wall loops', 'wall loops');
    expect(input).toHaveValue(5);
    await user.clear(input);
    await user.type(input, '3');

    // The typed value is what gets sent; the file's tick is unaffected and the
    // backend applies it first, so last-write-wins leaves 3 in the process JSON.
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized.wall_loops).toBe('3');
    });
  });
});

describe('SlicerSettingsPanel – filament-slot options', () => {
  const filamentChoices: FilamentChoice[] = [
    { index: 1, label: 'Bambu PLA Basic', color: '#FF0000' },
    { index: 2, label: 'Bambu Support for PLA', color: '#FFFFFF' },
  ];

  it("follows the slicer's own gating rather than being live regardless", async () => {
    // The interface picker sits behind have_support_material, so it greys out
    // with supports off — becoming a dropdown must not exempt it from the
    // rules every other option obeys.
    const user = userEvent.setup();
    await renderPanel({}, { filamentChoices });
    const off = await showOption(user, 'Support/raft interface', 'support_interface_filament');
    expect(off).toBeDisabled();
  });

  it('is operable once supports are switched on', async () => {
    const user = userEvent.setup();
    await renderPanel({ enable_support: true }, { filamentChoices });
    const on = await showOption(user, 'Support/raft interface', 'support_interface_filament');
    expect(on).toBeEnabled();
  });

  it('offers the picked filaments instead of a bare number field', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { filamentChoices });
    const control = await showOption(user, 'Support/raft base', 'support_filament');

    expect(control.tagName).toBe('SELECT');
    const labels = Array.from((control as HTMLSelectElement).options).map((o) => o.textContent);
    expect(labels).toEqual(['Default', '1: Bambu PLA Basic', '2: Bambu Support for PLA']);
  });

  it("defaults to the slicer's 0, meaning no specific filament", async () => {
    const user = userEvent.setup();
    await renderPanel({}, { filamentChoices });
    const control = await showOption(user, 'Support/raft base', 'support_filament');
    expect(control).toHaveValue('0');
  });

  it('sends the slot index the slicer expects', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ enable_support: true }, { filamentChoices });
    const control = await showOption(user, 'Support/raft interface', 'support_interface_filament');

    await user.selectOptions(control, '2');
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized.support_interface_filament).toBe('2');
    });
  });

  // G01·Н §9: a mix is offered where the slicer's own GUI offers one.
  const withMix: FilamentChoice[] = [...filamentChoices, { index: 3, label: 'Mixed filament 3', color: '#808080', mix: true }];

  it('offers no mix for supports on OrcaSlicer', async () => {
    const user = userEvent.setup();
    await renderPanel({ enable_support: true }, { filamentChoices: withMix, slicer: 'orcaslicer' });
    const control = (await showOption(user, 'Support/raft base', 'support_filament')) as HTMLSelectElement;
    expect(Array.from(control.options).map((o) => o.value)).toEqual(['0', '1', '2']);
  });

  it('keeps a mix the support already names on OrcaSlicer, rather than show another value', async () => {
    const user = userEvent.setup();
    await renderPanel({ enable_support: true, support_filament: '3' }, { filamentChoices: withMix, slicer: 'orcaslicer' });
    const control = (await showOption(user, 'Support/raft base', 'support_filament')) as HTMLSelectElement;
    expect(control).toHaveValue('3');
  });

  it('offers a mix for supports on Bambu Studio', async () => {
    const user = userEvent.setup();
    await renderPanel({ enable_support: true }, { filamentChoices: withMix, slicer: 'bambu_studio' });
    // Bambu Studio's tiers stop at Advanced.
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'support_filament');
    const control = (await waitFor(() => screen.getByLabelText(/^Support\/raft base/))) as HTMLSelectElement;
    expect(Array.from(control.options).map((o) => o.value)).toEqual(['0', '1', '2', '3']);
  });

  it('stays a plain number field when no filaments have been picked', async () => {
    // STL sources and the pre-plate-analysis window have no slot list yet;
    // an empty dropdown would be worse than the number input it replaced.
    const user = userEvent.setup();
    await renderPanel({}, { filamentChoices: [] });
    const control = await showOption(user, 'Support/raft base', 'support_filament');
    expect(control.tagName).toBe('INPUT');
  });

  it('leaves unrelated integer options alone', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { filamentChoices });
    const control = await showOption(user, 'Wall loops', 'wall loops');
    expect(control.tagName).toBe('INPUT');
  });
});

describe('SlicerSettingsPanel – the picked preset\'s values', () => {
  it('shows the preset value rather than the compiled-in default', async () => {
    // The reported bug: line_width defaults to 0 in OrcaSlicer's C++ (meaning
    // "derive from the nozzle"), so every Line width field read 0 regardless
    // of what the chosen preset actually sets.
    const user = userEvent.setup();
    await renderPanel({}, { presetValues: { line_width: '0.42' } });
    const input = await showOption(user, 'Default', 'line_width');
    expect(input).toHaveValue('0.42');
  });

  it('does not mark a preset value as a user change', async () => {
    // Comparing against the schema default would flag every field the preset
    // moved off the C++ default as edited, and send values nobody typed.
    const { onChange } = await renderPanel({}, { presetValues: { line_width: '0.42' } });
    await waitFor(() => expect(screen.getByPlaceholderText('Search settings')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: /Reset \d/ })).not.toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('sends an edit that differs from the preset', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({}, { presetValues: { line_width: '0.42' } });
    const input = await showOption(user, 'Default', 'line_width');

    await user.clear(input);
    await user.type(input, '0.5');

    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized.line_width).toBe('0.5');
    });
  });

  it('sends nothing for a value retyped to match the preset', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({}, { presetValues: { line_width: '0.42' } });
    const input = await showOption(user, 'Default', 'line_width');

    await user.clear(input);
    await user.type(input, '0.42');

    await waitFor(() => expect(onChange).toHaveBeenCalled());
    const [, serialized] = onChange.mock.calls.at(-1)!;
    expect(serialized).not.toHaveProperty('line_width');
  });

  it('reverts to the preset value, not the schema default', async () => {
    const user = userEvent.setup();
    await renderPanel({ line_width: '0.5' }, { presetValues: { line_width: '0.42' } });
    const input = await showOption(user, 'Default', 'line_width');
    expect(input).toHaveValue('0.5');

    const row = input.closest('div.group') as HTMLElement;
    await user.click(within(row).getByRole('button', { name: 'Reset to default' }));
    await waitFor(() => expect(screen.getByLabelText(/^Default/)).toHaveValue('0.42'));
  });

  it('says so when the preset values could not be read', async () => {
    await renderPanel({}, { presetValuesResolved: false });
    await waitFor(() => expect(screen.getByText(/Showing slicer defaults/)).toBeInTheDocument());
  });

  it('names the fix when the sidecar predates the endpoint', async () => {
    // The dominant case: a sidecar is rebuilt independently of BamDude's own
    // version, so a current BamDude against an old sidecar is normal, not a
    // misconfiguration. A generic "could not be read" sends that user hunting.
    //
    // ⚠️ Wording differs from upstream on purpose — we BUILD the sidecar from
    // our fork where they pull a published image, so the fix is "rebuild", not
    // "update".
    await renderPanel({}, { presetValuesResolved: false, presetValuesReason: 'sidecar_outdated' });
    await waitFor(() => expect(screen.getByText(/Rebuild the sidecar image/)).toBeInTheDocument());
  });

  it('distinguishes a sidecar that is missing from one that is merely old', async () => {
    await renderPanel({}, { presetValuesResolved: false, presetValuesReason: 'not_configured' });
    await waitFor(() => expect(screen.getByText(/no slicer sidecar is configured/)).toBeInTheDocument());
    expect(screen.queryByText(/Update the sidecar image/)).not.toBeInTheDocument();
  });

  it('distinguishes a sidecar that did not answer', async () => {
    await renderPanel({}, { presetValuesResolved: false, presetValuesReason: 'sidecar_unavailable' });
    await waitFor(() => expect(screen.getByText(/did not answer/)).toBeInTheDocument());
    expect(screen.queryByText(/Update the sidecar image/)).not.toBeInTheDocument();
  });

  it('shows no such notice when they resolved', async () => {
    await renderPanel({}, { presetValues: { line_width: '0.42' }, presetValuesResolved: true });
    await waitFor(() => expect(screen.getByPlaceholderText('Search settings')).toBeInTheDocument());
    expect(screen.queryByText(/Showing slicer defaults/)).not.toBeInTheDocument();
  });
});

describe('SlicerSettingsPanel – a file value that would override the picked preset', () => {
  const sourceOverrides: DesignOverride[] = [
    { key: 'layer_height', value: '0.2', printer_coupled: false, preset_defining: true },
  ];

  it('names the conflict instead of calling it just "from file" (upstream 7e77bf58)', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides, initialSelected: [] });
    await user.click(screen.getByRole('button', { name: 'Expert' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'layer height');
    await waitFor(() => expect(screen.getAllByText('overrides preset').length).toBeGreaterThan(0));
  });
});

describe("SlicerSettingsPanel – what the slicer's rules are read against (upstream b1f5ec96, #2942)", () => {
  /** The designer's own support configuration, as a real file records it. */
  const supportSource: DesignOverride[] = [
    { key: 'support_type', value: 'normal(auto)', printer_coupled: false, preset_defining: false },
    { key: 'enable_support', value: '1', printer_coupled: false, preset_defining: false },
  ];

  it("honours the picked preset's value, not the compiled-in default", async () => {
    // A process preset with supports on, nothing typed. The rules used to see
    // the typed values alone, fall back to the schema's `enable_support: false`
    // and grey out the whole Support page while the slice ran supports.
    const user = userEvent.setup();
    await renderPanel({}, { presetValues: { enable_support: '1' } });
    const type = await showOption(user, 'Type', 'support_type');
    expect(type).toBeEnabled();
  });

  it('still greys the page out when the preset really has supports off', async () => {
    const user = userEvent.setup();
    await renderPanel({}, { presetValues: { enable_support: '0' } });
    const type = await showOption(user, 'Type', 'support_type');
    expect(type).toBeDisabled();
  });

  it("counts a switched-on source setting as one of the slice's values", async () => {
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides: supportSource, initialSelected: ['enable_support'] });
    const type = await showOption(user, 'Type', 'support_type');
    expect(type).toBeEnabled();
  });

  it("leaves the file's tick operable on a row the slicer has greyed out", async () => {
    // "Is this option in play" and "where does its value come from" are
    // different questions; folding them together left a ticked source setting
    // applied to the slice with nothing on screen able to clear it.
    const user = userEvent.setup();
    await renderPanel({}, { sourceOverrides: supportSource, initialSelected: ['support_type'] });
    const type = await showOption(user, 'Type', 'support_type');
    expect(type).toBeDisabled();

    const tick = screen.getByRole('checkbox', { name: /Use the source file's value for Type/ });
    expect(tick).toBeEnabled();
    expect(tick).toBeChecked();
    await user.click(tick);
    expect(tick).not.toBeChecked();
  });
});

describe('SlicerSettingsPanel – the slicer that slices', () => {
  /** Studio's tab has no Expert tier: its widest is Advanced. */
  async function showStudioOption(user: ReturnType<typeof userEvent.setup>, label: string, search: string) {
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    const box = screen.getByPlaceholderText('Search settings');
    await user.clear(box);
    await user.type(box, search);
    return waitFor(() => screen.getByLabelText(new RegExp(`^${label}`)));
  }

  it("shows Bambu Studio's own process tab and tiers for a Studio slice", async () => {
    const user = userEvent.setup();
    await renderPanel({}, { slicer: 'bambu_studio' });
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    for (const page of ['Quality', 'Strength', 'Speed', 'Support', 'Others']) {
      expect(screen.getByRole('button', { name: page })).toBeInTheDocument();
    }
    expect(screen.getByRole('button', { name: 'Simple' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Advanced' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Expert' })).not.toBeInTheDocument();
  });

  it('keeps the expert tier for an OrcaSlicer slice', async () => {
    await renderPanel();
    expect(screen.getByRole('button', { name: 'Expert' })).toBeInTheDocument();
  });

  it('hides what Studio hides for a Bambu Lab printer, as Studio does', async () => {
    // ConfigManipulation: `if (is_BBL_Printer) toggle_line(<jerk>, false)` – a
    // hidden line, not a greyed field.
    const user = userEvent.setup();
    await renderPanel({}, { slicer: 'bambu_studio' });
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'default_jerk');
    await waitFor(() => expect(screen.getByText('No settings match this search.')).toBeInTheDocument());
  });

  it('still shows a hidden option that carries a value of this slice, greyed, so it can be undone', async () => {
    const user = userEvent.setup();
    await renderPanel({ default_jerk: '9' }, { slicer: 'bambu_studio' });
    const jerk = await showStudioOption(user, 'Default', 'default_jerk');
    expect(jerk).toBeDisabled();
    expect(jerk).toHaveValue(9);
  });

  it("greys out what Studio's rules switch off and frees it when they allow", async () => {
    // toggle_field("support_type", have_support_material)
    const user = userEvent.setup();
    await renderPanel({}, { slicer: 'bambu_studio' });
    expect(await showStudioOption(user, 'Type', 'support_type')).toBeDisabled();
  });

  it("serialises through Studio's own schema", async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({}, { slicer: 'bambu_studio' });
    const input = await showStudioOption(user, 'Sparse infill density', 'sparse infill density');
    await user.clear(input);
    await user.type(input, '35');
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized.sparse_infill_density).toBe('35%');
    });
  });

  it('says a value Studio does not take, keeps it in the field and sends nothing for it', async () => {
    // "rectilinear" is OrcaSlicer's; Studio writes its rectilinear infill as "zig-zag".
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ sparse_infill_pattern: 'rectilinear' }, { slicer: 'bambu_studio' });
    const pattern = await showStudioOption(user, 'Sparse infill pattern', 'sparse infill pattern');
    expect(pattern).toHaveValue('rectilinear');
    expect(screen.getByText('This slicer does not take the value rectilinear – it is not sent.')).toBeInTheDocument();
    const density = await showStudioOption(user, 'Sparse infill density', 'sparse infill density');
    await user.clear(density);
    await user.type(density, '35');
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized).toEqual({ sparse_infill_density: '35%' });
    });
  });

  it("says the range of a number outside Studio's own, and sends nothing for it", async () => {
    // 0 is OrcaSlicer's "use the overlap threshold"; Studio's threshold starts at 1.
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ enable_support: true, support_threshold_angle: '0' }, { slicer: 'bambu_studio' });
    const angle = await showStudioOption(user, 'Threshold angle', 'threshold angle');
    expect(angle).toHaveValue(0);
    expect(screen.getByText('This slicer takes 1 to 90 – 0 is not sent.')).toBeInTheDocument();
    await user.clear(angle);
    await user.type(angle, '45');
    await waitFor(() => {
      const [, serialized] = onChange.mock.calls.at(-1)!;
      expect(serialized).toEqual({ enable_support: '1', support_threshold_angle: '45' });
    });
    expect(screen.queryByText(/This slicer takes 1 to 90/)).not.toBeInTheDocument();
  });

  it('says a number set under OrcaSlicer means something else here, and uses it here on request', async () => {
    // Support walls 0: OrcaSlicer's automatic count, Studio's infill-only support.
    const user = userEvent.setup();
    const { onChange } = await renderPanel(
      { tree_support_wall_count: '0' },
      { slicer: 'bambu_studio', initialSetUnder: { tree_support_wall_count: 'orcaslicer' } },
    );
    await showStudioOption(user, 'Support wall loops', 'support wall loops');
    expect(screen.getByText('Set under the other slicer, where 0 means something else – it is not sent.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Use it here' }));
    await waitFor(() => {
      const [values, serialized, changed] = onChange.mock.calls.at(-1)!;
      expect(values).toEqual({ tree_support_wall_count: '0' });
      expect(serialized).toEqual({ tree_support_wall_count: '0' });
      expect(changed).toBe('tree_support_wall_count');
    });
    expect(screen.queryByText(/means something else/)).not.toBeInTheDocument();
  });

  it("resets a value Studio does not take, and keeps the values of options only OrcaSlicer has", async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ sparse_infill_pattern: 'rectilinear', staggered_inner_seams: true }, { slicer: 'bambu_studio' });
    await user.click(screen.getByRole('button', { name: 'Reset 1' }));
    await waitFor(() => {
      const [values] = onChange.mock.calls.at(-1)!;
      expect(values).toEqual({ staggered_inner_seams: true });
    });
  });

  it('offers the support styles Studio offers for the support type', async () => {
    const user = userEvent.setup();
    await renderPanel({ enable_support: true, support_type: 'tree(auto)' }, { slicer: 'bambu_studio' });
    const style = await showStudioOption(user, 'Style', 'support_style');
    const offered = within(style).getAllByRole('option').map((o) => o.textContent);
    expect(offered).toEqual(['Default', 'Tree Slim', 'Tree Strong', 'Tree Hybrid', 'Tree Organic']);
  });

  it("lists a file's setting that Studio's tab does not show among the file's other settings", async () => {
    // staggered_inner_seams is OrcaSlicer's; Studio's tab has no row for it.
    await renderPanel({}, {
      slicer: 'bambu_studio',
      sourceOverrides: [{ key: 'staggered_inner_seams', value: '1', printer_coupled: false }],
      initialSelected: ['staggered_inner_seams'],
    });
    await waitFor(() => expect(screen.getByText('Other settings from this file')).toBeInTheDocument());
    expect(screen.getByText('staggered_inner_seams')).toBeInTheDocument();
  });
});

describe("SlicerSettingsPanel – what the slicer's validate refuses", () => {
  /** The preset's own values, read by the sidecar. */
  const preset = { wall_loops: '2', top_shell_layers: '4', sparse_infill_density: '15%', enable_support: '0', spiral_mode: '0' };
  /** The notice line that starts with `start`. */
  const notice = (start: string) =>
    screen.getByText((_, el) => el?.tagName === 'P' && (el.textContent ?? '').startsWith(start));

  it('holds back a value of a refused combination, says it and mends it on request', async () => {
    const user = userEvent.setup();
    const { onChange } = await renderPanel({ spiral_mode: true }, { presetValues: preset, presetValuesResolved: true });
    const line = notice('Spiral vase needs');
    expect(line.textContent).toContain('Wall loops 1, Sparse infill density 0%, Top shell layers 0.');
    expect(line.textContent).toContain('Not sent: Spiral vase.');
    await user.click(within(line).getByRole('button', { name: 'Set them so' }));
    await waitFor(() => {
      const [values, serialized] = onChange.mock.calls.at(-1)!;
      expect(values).toEqual({ spiral_mode: true, wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0' });
      expect(serialized).toEqual({ spiral_mode: '1', wall_loops: '1', sparse_infill_density: '0%', top_shell_layers: '0' });
    });
    expect(screen.queryByText(/Spiral vase needs/)).not.toBeInTheDocument();
  });

  it('names an option the slicer gives no label in words of ours', async () => {
    await renderPanel({ spiral_mode: true, enforce_support_layers: '3' }, { presetValues: preset, presetValuesResolved: true });
    const line = notice('Spiral vase needs');
    expect(line.textContent).toContain('Enforced support layers 0');
    expect(line.textContent).toContain('Not sent: Spiral vase, Enforced support layers.');
  });

  it('marks the held row', async () => {
    const user = userEvent.setup();
    await renderPanel({ spiral_mode: true }, { presetValues: preset, presetValuesResolved: true });
    await showOption(user, 'Spiral vase', 'spiral vase');
    expect(screen.getByText('Not sent: the slicer refuses it together with the settings named above.')).toBeInTheDocument();
  });

  it('only says a combination that rests on the preset while its values are not known', async () => {
    await renderPanel({ spiral_mode: true });
    const line = notice("The preset's own values are not known");
    expect(line.textContent).toContain('Spiral vase needs');
    expect(line.textContent).not.toContain('Not sent');
  });

  it('holds back a combination the values set here make alone while the preset’s are not known', async () => {
    await renderPanel({ spiral_mode: true, wall_loops: '3' });
    const line = notice('Spiral vase needs');
    expect(line.textContent).toContain('Not sent: Spiral vase, Wall loops.');
    expect(screen.queryByText(/^The preset's own values are not known/)).not.toBeInTheDocument();
  });

  it('holds a line width to the printer’s nozzle, OrcaSlicer’s bridge to its smallest', async () => {
    // `validate` leaves the default width out; each object's check (`Print::validate`) holds it as the others.
    await renderPanel(
      { line_width: '3', outer_wall_line_width: '2.5', bridge_line_width: '0.5' },
      { presetValues: preset, presetValuesResolved: true, nozzleDiameters: [0.4] },
    );
    expect(notice("Outer wall is wider than this printer's 0.4 mm nozzle allows").textContent).toContain('2 mm at most.');
    expect(notice("Default is wider than this printer's 0.4 mm nozzle allows").textContent).toContain('2 mm at most.');
    expect(notice("Bridge may be no wider than this printer's smallest nozzle, 0.4 mm.")).toBeInTheDocument();
  });

  it('holds a layer to the nozzle and says the lines no wider than it', async () => {
    await renderPanel(
      { layer_height: '0.6', line_width: '0.5' },
      { presetValues: preset, presetValuesResolved: true, nozzleDiameters: [0.4] },
    );
    const layer = notice("Layer height may be no higher than this printer's 0.4 mm nozzle.");
    expect(layer.textContent).toContain('Not sent: Layer height.');
    const lines = notice('The slicer refuses a line no wider than the layer (Layer height, 0.6 mm): Default.');
    expect(lines.textContent).toContain('Not sent: Layer height, Default.');
  });

  it('holds a layer to Bambu Studio’s own nozzle, not to the first the printer lists', async () => {
    await renderPanel(
      { layer_height: '0.3' },
      { slicer: 'bambu_studio', presetValues: preset, presetValuesResolved: true, nozzleDiameters: [0.4], primaryNozzle: 0.2 },
    );
    expect(notice("Layer height may be no higher than this printer's 0.2 mm nozzle.").textContent).toContain(
      'Not sent: Layer height.',
    );
  });

  it('judges no line width while the printer’s nozzles are unknown', async () => {
    await renderPanel({ outer_wall_line_width: '2.5' }, { presetValues: preset, presetValuesResolved: true });
    expect(screen.queryByText(/is wider than this printer/)).not.toBeInTheDocument();
  });

  it('says a value at the bound validate refuses below, and sends nothing for it', async () => {
    const user = userEvent.setup();
    await renderPanel({ layer_height: '0' }, { slicer: 'bambu_studio' });
    await user.click(screen.getByRole('button', { name: 'Advanced' }));
    await user.type(screen.getByPlaceholderText('Search settings'), 'layer height');
    await waitFor(() => expect(screen.getByText('This slicer takes more than 0 – 0 is not sent.')).toBeInTheDocument());
  });
});

describe("SlicerSettingsPanel – the file's own values the slicer does not take", () => {
  it('says a value the two slicers read differently is not sent while the file does not say which wrote it', async () => {
    const user = userEvent.setup();
    const sourceOverrides: DesignOverride[] = [{ key: 'brim_type', value: 'brim_ears', printer_coupled: false }];
    await renderPanel({}, { sourceOverrides, initialSelected: ['brim_type'], sourceSlicer: null });
    await showOption(user, 'Brim type', 'brim type');
    expect(
      screen.getByText('The file does not say which slicer wrote it, and the two read brim_ears differently – it is not sent.'),
    ).toBeInTheDocument();
  });

  it('takes it from a file the slicing slicer wrote', async () => {
    const user = userEvent.setup();
    const sourceOverrides: DesignOverride[] = [{ key: 'brim_type', value: 'brim_ears', printer_coupled: false }];
    await renderPanel({}, { sourceOverrides, initialSelected: ['brim_type'], sourceSlicer: 'orcaslicer' });
    await showOption(user, 'Brim type', 'brim type');
    expect(screen.queryByText(/is not sent/)).not.toBeInTheDocument();
  });

  it('says a program the file names is never sent', async () => {
    const sourceOverrides: DesignOverride[] = [{ key: 'post_process', value: '/bin/sh x', printer_coupled: false }];
    await renderPanel({}, { sourceOverrides, initialSelected: ['post_process'], sourceSlicer: 'orcaslicer' });
    await waitFor(() => expect(screen.getByText('Other settings from this file')).toBeInTheDocument());
    expect(screen.getByText('It names a program or plugin to run – it is never sent.')).toBeInTheDocument();
  });
});

describe("SlicerSettingsPanel – a row against the file's value it is set over", () => {
  // A ticked file value the slicer takes is what a row's value changes: the
  // preset's own value set back over it is a change (sent, resettable), the
  // file's own value is none.
  const sourceOverrides: DesignOverride[] = [{ key: 'wall_loops', value: '5', printer_coupled: false }];
  const extra = {
    sourceOverrides,
    initialSelected: ['wall_loops'],
    sourceSlicer: 'orcaslicer' as const,
    presetValues: { wall_loops: '2' },
    presetValuesResolved: true,
  };

  it("marks the preset's own value, set over the file's, as a change", async () => {
    const user = userEvent.setup();
    await renderPanel({ wall_loops: '2' }, extra);
    const input = await showOption(user, 'Wall loops', 'wall loops');
    const row = input.closest('div.group') as HTMLElement;
    expect(within(row).getByRole('button', { name: 'Reset to default' })).toBeEnabled();
  });

  it("marks the file's own value as no change", async () => {
    const user = userEvent.setup();
    await renderPanel({ wall_loops: '5' }, extra);
    const input = await showOption(user, 'Wall loops', 'wall loops');
    const row = input.closest('div.group') as HTMLElement;
    expect(within(row).getByRole('button', { name: 'Reset to default' })).toBeDisabled();
  });
});
