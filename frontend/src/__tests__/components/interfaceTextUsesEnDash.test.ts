// @vitest-environment node
/**
 * Text a person reads takes the en dash `–`, never the em dash `—`.
 *
 * The owner's choice (2026-12-09): the long dash is hard to read in an
 * interface. Read on every string literal, template piece and JSX text in
 * `src/` (the locale files included), outside the tests. Comments are trivia,
 * not nodes, and keep whatever dash they have; a regular expression is a
 * pattern, not text, and may match either dash.
 *
 * The text is read as it is shown, not as it is spelt: `'\u2014'` in a string
 * and `&mdash;` in JSX are the same long dash on screen.
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import ts from 'typescript';

const SRC = join(process.cwd(), 'src');
// Any way the source can spell the dash: a file without one is not parsed.
const EM_IN_SOURCE = /—|\\u2014|\\u\{2014\}|&mdash;|&#8212;|&#x2014;/i;
// The dash in the text a node shows: string escapes are already decoded in
// `.text`, JSX text and attribute strings keep their HTML entities.
const EM_SHOWN = /—|&mdash;|&#8212;|&#x2014;/i;
const TEXT_KINDS = new Set([
  ts.SyntaxKind.StringLiteral,
  ts.SyntaxKind.NoSubstitutionTemplateLiteral,
  ts.SyntaxKind.TemplateHead,
  ts.SyntaxKind.TemplateMiddle,
  ts.SyntaxKind.TemplateTail,
  ts.SyntaxKind.JsxText,
]);

function walk(dir: string, out: string[] = []): string[] {
  for (const d of readdirSync(dir, { withFileTypes: true })) {
    const p = join(dir, d.name);
    if (d.isDirectory()) {
      if (d.name !== '__tests__') walk(p, out);
    } else if (/\.tsx?$/.test(d.name) && !d.name.endsWith('.d.ts')) {
      out.push(p);
    }
  }
  return out;
}

/** Lines of `text` whose shown text holds the em dash. */
function offendingLines(path: string, text: string): number[] {
  if (!EM_IN_SOURCE.test(text)) return [];
  const kind = path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
  const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, kind);
  const lines: number[] = [];
  const visit = (node: ts.Node) => {
    if (TEXT_KINDS.has(node.kind) && EM_SHOWN.test((node as ts.LiteralLikeNode).text)) {
      lines.push(source.getLineAndCharacterOfPosition(node.getStart(source)).line + 1);
    }
    node.forEachChild(visit);
  };
  visit(source);
  return lines;
}

function offenders(): string[] {
  const found: string[] = [];
  for (const path of walk(SRC)) {
    const where = relative(SRC, path).split(sep).join('/');
    for (const line of offendingLines(path, readFileSync(path, 'utf8'))) found.push(`${where}:${line}`);
  }
  return found;
}

/** The slicer panel's Ukrainian catalogues: strings shown as they are, so read as JSON values. */
function catalogueOffenders(): string[] {
  const found: string[] = [];
  const root = join(SRC, 'data', 'slicer');
  for (const slicer of readdirSync(root, { withFileTypes: true })) {
    if (!slicer.isDirectory()) continue;
    for (const name of ['process-uk.json', 'process-uk-overrides.json', 'filament-uk.json', 'filament-uk-overrides.json']) {
      const strings = JSON.parse(readFileSync(join(root, slicer.name, name), 'utf8')) as Record<string, string>;
      for (const [source, text] of Object.entries(strings)) {
        if (text.includes('\u2014')) found.push(`${slicer.name}/${name}: ${source.slice(0, 60)}`);
      }
    }
  }
  return found;
}

describe('interface text', () => {
  it('uses the en dash, never the em dash', () => {
    expect(offenders()).toEqual([]);
  }, 60_000); // it parses every source file

  it("uses the en dash in the slicer panel's Ukrainian catalogues", () => {
    // scripts/sync_slicer_translations.py writes a catalogue's em dash as an en dash.
    expect(catalogueOffenders()).toEqual([]);
  });

  it('reads the dash as it is shown, however the source spells it', () => {
    const spelt = [
      "const a = 'one — two';",
      "const b = 'one \\u2014 two';",
      'const c = `one \\u{2014} ${x} two`;',
      'const d = <p>one &mdash; two</p>;',
      'const e = <p title="one &#8212; two" />;',
    ].join('\n');
    expect(offendingLines('sample.tsx', spelt)).toEqual([1, 2, 3, 4, 5]);
  });

  it('finds a file whose only long dash is the character, an escape or an entity', () => {
    // Each alone, so every spelling has to reach the prefilter by itself.
    for (const spelt of [
      "const a = 'one — two';",
      "const b = 'one \\u2014 two';",
      'const c = `one \\u{2014} two`;',
      'const d = <p>one &mdash; two</p>;',
      'const e = <p title="one &#x2014; two" />;',
      'const f = <p>one &#8212; two</p>;',
    ]) {
      expect(offendingLines('sample.tsx', spelt)).toEqual([1]);
    }
  });

  it('leaves comments, patterns and the en dash alone', () => {
    const fine = [
      '// one — two',
      "const a = 'one – two';",
      'const b = /—|\\u2014/;',
    ].join('\n');
    expect(offendingLines('sample.ts', fine)).toEqual([]);
  });
});
