// @vitest-environment node
/**
 * Text a person reads takes the en dash `–`, never the em dash `—`.
 *
 * The owner's choice (2026-12-09): the long dash is hard to read in an
 * interface. Read on every string literal, template piece and JSX text in
 * `src/` (the locale files included), outside the tests. Comments are trivia,
 * not nodes, and keep whatever dash they have; a regular expression is a
 * pattern, not text, and may match either dash.
 */
import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import ts from 'typescript';

const SRC = join(process.cwd(), 'src');
const EM = '—';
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

function offenders(): string[] {
  const found: string[] = [];
  for (const path of walk(SRC)) {
    const text = readFileSync(path, 'utf8');
    if (!text.includes(EM)) continue;
    const kind = path.endsWith('x') ? ts.ScriptKind.TSX : ts.ScriptKind.TS;
    const source = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, kind);
    const visit = (node: ts.Node) => {
      if (TEXT_KINDS.has(node.kind) && node.getText(source).includes(EM)) {
        const { line } = source.getLineAndCharacterOfPosition(node.getStart(source));
        found.push(`${relative(SRC, path).split(sep).join('/')}:${line + 1}`);
      }
      node.forEachChild(visit);
    };
    visit(source);
  }
  return found;
}

describe('interface text', () => {
  it('uses the en dash, never the em dash', () => {
    expect(offenders()).toEqual([]);
  });
});
