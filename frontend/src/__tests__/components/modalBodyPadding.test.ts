// @vitest-environment node
/**
 * A dialog's content keeps off the panel's edges. The modal shell gives its
 * body no padding of its own (a migrated modal kept its inner markup as it
 * was), so each dialog asks for it — and the ones that did not were copied
 * into new ones: the archive's «What the print cost», the downtime and the
 * spare-parts dialogs all sat flush against the panel's edges.
 *
 * Every `<Modal>` that is not a lightbox passes one of these:
 * 1. `bodyClassName` pads horizontally (`p-*` / `px-*`);
 * 2. its first child element pads horizontally, or is a `CardContent` /
 *    `CardHeader` (which do);
 * 3. the line above says where its padding lives instead —
 *    `// modal-body: panes` (or `{/* modal-body: panes *\/}`): `panes` (its own
 *    columns pad themselves), `table` (padded cells), `layout` (a padded block
 *    after an overlay or a nested dialog), `card` (a card on a transparent panel).
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const SRC = join(process.cwd(), 'src');
const MARKER = /(\/\/|\{\/\*)\s*modal-body:\s*(panes|table|layout|card)\b/;
const PADS = /(?:^|[\s"'`{])(?:[a-z]+:)?(?:p|px)-(?:\d|\[)/;
const PADDED_COMPONENTS = new Set(['CardContent', 'CardHeader']);

function walk(dir: string, out: string[] = []): string[] {
  for (const d of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, d.name);
    if (d.isDirectory()) {
      if (d.name !== '__tests__') walk(p, out);
    } else if (d.name.endsWith('.tsx')) {
      out.push(p);
    }
  }
  return out;
}

/** Index just past the `>` that closes the JSX opening tag starting at `start`, honouring braces and strings. */
function tagEnd(src: string, start: number): number {
  let depth = 0;
  let str: string | null = null;
  for (let i = start; i < src.length; i++) {
    const c = src[i];
    if (str) {
      if (c === str && src[i - 1] !== '\\') str = null;
    } else if (c === '"' || c === "'" || c === '`') {
      str = c;
    } else if (c === '{') {
      depth++;
    } else if (c === '}') {
      depth--;
    } else if (c === '>' && depth === 0) {
      return i + 1;
    }
  }
  return -1;
}

function className(tag: string): string {
  return /className=("[^"]*"|\{`[^`]*`\}|\{'[^']*'\})/.exec(tag)?.[1] ?? '';
}

function unpaddedDialogs(): string[] {
  const offenders: string[] = [];
  for (const path of walk(SRC)) {
    const rel = relative(SRC, path).split(sep).join('/');
    if (rel === 'components/Modal.tsx') continue;
    const src = readFileSync(path, 'utf8');
    const lines = src.split('\n');
    const re = /<Modal\b/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(src))) {
      const end = tagEnd(src, m.index);
      const head = src.slice(m.index, end);
      if (head.trimEnd().endsWith('/>') || /variant="lightbox"/.test(head)) continue;
      const line = src.slice(0, m.index).split('\n').length;
      if (MARKER.test(lines[line - 2] ?? '')) continue;
      const body = /bodyClassName=("[^"]*"|\{[^}]*\})/.exec(head)?.[1] ?? '';
      if (PADS.test(body)) continue;
      const inner = src.slice(end, src.indexOf('</Modal>', end));
      const first = /<([A-Za-z][\w.]*)/.exec(inner);
      if (first) {
        if (PADDED_COMPONENTS.has(first[1])) continue;
        const firstTag = inner.slice(first.index, tagEnd(inner, first.index));
        if (PADS.test(className(firstTag))) continue;
      }
      offenders.push(`${rel}:${line}`);
    }
  }
  return offenders;
}

describe('a dialog keeps its content off the panel’s edges', () => {
  it('every <Modal> body is padded, or says where its padding lives', () => {
    expect(unpaddedDialogs()).toEqual([]);
  });
});
