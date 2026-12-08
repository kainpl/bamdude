// @vitest-environment node
/**
 * A hover hint is the app's own: an element carries `data-hint`, and the one
 * `HintLayer` shows it themed. A native `title` on a DOM element brings the
 * browser's own tooltip back beside — or instead of — the themed one; this scan
 * is what stops the next one.
 *
 * Checked on every JSX opening tag in `src/**\/*.tsx`: a DOM element (a
 * lower-case tag) or a component that hands its props to one (`DOM_FORWARDING`)
 * has no `title=` of its own. Two tags keep it, because the browser needs it:
 * `<option>` (a native list draws its own rows) and `<iframe>` (its accessible
 * name). A component's `title` prop (a dialog's heading) is not an attribute
 * and is not read.
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const SRC = join(process.cwd(), 'src');
/** Components that spread their props onto a DOM element, `title` included. */
const DOM_FORWARDING = new Set(['Button', 'Link', 'NavLink', 'RouterLink', 'SectionLink', 'Select']);
const KEEPS_TITLE = new Set(['option', 'iframe']);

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

/** Index after the string or comment starting at `i`, or `i` when none starts there. */
function skipLiteral(src: string, i: number): number {
  const c = src[i];
  if (c === '/' && src[i + 1] === '/') {
    const end = src.indexOf('\n', i);
    return end === -1 ? src.length : end;
  }
  if (c === '/' && src[i + 1] === '*') {
    const end = src.indexOf('*/', i + 2);
    return end === -1 ? src.length : end + 2;
  }
  if (c === '"' || c === "'" || c === '`') {
    let j = i + 1;
    while (j < src.length && src[j] !== c) j += src[j] === '\\' ? 2 : 1;
    return j + 1;
  }
  return i;
}

/** Every opening tag's name, line and whether it has a `title=` attribute of its own. */
function titledTags(src: string): { name: string; line: number }[] {
  const out: { name: string; line: number }[] = [];
  const re = /<([A-Za-z][\w.]*)\b/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(src))) {
    let i = m.index + m[0].length;
    let depth = 0;
    let titled = false;
    while (i < src.length) {
      // A string or a comment — an attribute value, JavaScript inside braces, a comment
      // between attributes — may hold a quote, a brace or a `>` of its own.
      const skipped = skipLiteral(src, i);
      if (skipped !== i) {
        i = skipped;
        continue;
      }
      const c = src[i];
      if (c === '{') depth += 1;
      else if (c === '}') depth -= 1;
      else if (c === '>' && depth === 0) break;
      else if (depth === 0 && /\s/.test(c) && src.startsWith('title=', i + 1)) titled = true;
      i += 1;
    }
    if (titled) out.push({ name: m[1], line: src.slice(0, m.index).split('\n').length });
  }
  return out;
}

describe('hover hint ownership', () => {
  it('no DOM element carries a native title — its hint is a data-hint', () => {
    const bad: string[] = [];
    for (const path of walk(SRC)) {
      const file = relative(SRC, path).split(sep).join('/');
      for (const tag of titledTags(readFileSync(path, 'utf8'))) {
        const dom = /^[a-z]/.test(tag.name) || DOM_FORWARDING.has(tag.name);
        if (dom && !KEEPS_TITLE.has(tag.name)) bad.push(`${file}:${tag.line} <${tag.name} title=…> — use data-hint`);
      }
    }
    expect(bad).toEqual([]);
  });
});
