/**
 * A queue row names the tray each mapped filament takes (owner, 2026-12-21).
 *
 * The row read «PETG · Cyan» – the file's colour – after the person had pinned the
 * slot to the PETG in A2: nothing said what the printer would actually print from.
 * A mapped filament now reads «file → tray»: the tray's own material and colour and
 * its label, amber when the tray holds a material the file's cannot be printed with
 * or the printer reports no filament type there – naming, then, the AMS Backup trays
 * that may feed it.
 */

import { describe, it, expect } from 'vitest';
import { screen } from '@testing-library/react';
import { render, getByHint, queryByHint } from '../utils';
import { RowFilament } from '../../components/QueueNew/RowFilament';
import { getColorName } from '../../utils/colors';

const FILE = { type: 'PETG', color: '#00FFFF' };
const tray = (over: Partial<NonNullable<Parameters<typeof RowFilament>[0]['filament']['tray']>> = {}) => ({
  label: 'A2',
  type: 'PETG',
  color: '4A4A4AFF',
  mismatch: false,
  empty: false,
  backups: [],
  wanted: null,
  ...over,
});

describe('RowFilament', () => {
  it('names the file filament alone when no tray is mapped', () => {
    render(<RowFilament filament={FILE} />);
    expect(screen.getByText(`PETG · ${getColorName('#00FFFF', 'PETG')}`)).toBeInTheDocument();
    expect(screen.queryByText('→')).not.toBeInTheDocument();
  });

  it('names the tray the filament takes, its material and colour, after the file', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray() }} />);
    expect(screen.getByText(`PETG · ${getColorName('#00FFFF', 'PETG')}`)).toBeInTheDocument();
    expect(screen.getByText('→')).toBeInTheDocument();
    expect(screen.getByText(`PETG · ${getColorName('#4A4A4A', 'PETG')} (A2)`)).toBeInTheDocument();
    expect(getByHint('Prints from A2')).toBeInTheDocument();
    expect(queryByHint(/cannot print/)).toBeNull();
  });

  it('marks a tray whose material the file cannot be printed with', () => {
    render(<RowFilament filament={{ type: 'PLA', color: '#FFFFFF', tray: tray({ mismatch: true, wanted: 'PLA' }) }} />);
    const mark = getByHint('A2 holds PETG – the job asks for PLA');
    expect(mark.className).toMatch(/amber/);
  });

  it('marks a tray the printer reports no filament type in', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ type: null, color: null, empty: true }) }} />);
    expect(screen.getByText('A2 – no filament type')).toBeInTheDocument();
    expect(getByHint('The printer reports no filament type in A2').className).toMatch(/amber/);
  });

  it('names the AMS Backup trays that may feed it', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ type: null, color: null, empty: true, backups: ['A3', 'A4'] }) }} />);
    expect(screen.getByText('A2 – no filament type')).toBeInTheDocument();
    expect(getByHint('The printer reports no filament type in A2 – AMS Backup may feed from A3, A4').className).toMatch(/amber/);
  });

  it('names only the tray of a printer not heard from', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ type: null, color: null }) }} />);
    expect(screen.getByText('A2')).toBeInTheDocument();
    expect(getByHint('Prints from A2').className).not.toMatch(/amber/);
  });
});
