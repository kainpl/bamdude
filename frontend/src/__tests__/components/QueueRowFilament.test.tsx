/**
 * A queue row names the tray each mapped filament takes (owner, 2026-12-21).
 *
 * The row read «PETG · Cyan» – the file's colour – after the person had pinned the
 * slot to the PETG in A2: nothing said what the printer would actually print from.
 * A mapped filament now reads «file → tray»: the tray's own material and colour and
 * its label, amber when the tray holds a material the file's cannot be printed with
 * or the printer reports no filament there; a pinned tray that ran empty names the
 * AMS Backup twin routing feeds from instead.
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
  backup_for: null,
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

  it('marks a tray the printer reports no filament in', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ type: null, color: null, empty: true }) }} />);
    expect(screen.getByText('A2 – no filament')).toBeInTheDocument();
    expect(getByHint('The printer reports no filament in A2').className).toMatch(/amber/);
  });

  it('names the backup twin that feeds an empty pinned tray', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ label: 'A3', backup_for: 'A2' }) }} />);
    expect(screen.getByText(`PETG · ${getColorName('#4A4A4A', 'PETG')} (A3)`)).toBeInTheDocument();
    expect(getByHint('A2 is empty – AMS Backup feeds from A3').className).not.toMatch(/amber/);
  });

  it('names only the tray of a printer not heard from', () => {
    render(<RowFilament filament={{ ...FILE, tray: tray({ type: null, color: null }) }} />);
    expect(screen.getByText('A2')).toBeInTheDocument();
    expect(getByHint('Prints from A2').className).not.toMatch(/amber/);
  });
});
