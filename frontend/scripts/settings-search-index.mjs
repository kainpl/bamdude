// Builds the Settings search index: for every section of the Settings page
// (an element with an `id="card-…"` or `id="page-…"`), the i18n keys of the
// texts drawn inside it — setting names, descriptions, hints, options.
//
// The page translates those keys in the reader's language at search time, so
// a search finds a setting by what the reader actually sees, in either locale,
// and lands on the card that holds it.
//
// How a key is attributed: the walk starts at the Settings page sources and
// follows every component a section renders (relative imports only). A
// `t('key')` call belongs to the innermost element with a section id around
// it; inside a followed component, to the component's own section if it draws
// exactly one, else to the section that rendered it. Shared primitives
// (buttons, modals, inputs) are not followed, and `common.*`, toast and error
// keys are dropped — they are not what anybody searches Settings for.
//
//   node scripts/settings-search-index.mjs          write the index
//   node scripts/settings-search-index.mjs --check  exit 1 when it is stale
//   node scripts/settings-search-index.mjs --anchors  print every section id found (JSON)

import fs from 'node:fs';
import path from 'node:path';
import url from 'node:url';

const scriptDir = path.dirname(url.fileURLToPath(import.meta.url));
const frontendDir = path.resolve(scriptDir, '..');
const srcDir = path.join(frontendDir, 'src');
const outFile = path.join(srcDir, 'components/settings/tree/settingsSearchIndex.generated.json');
const tsPath = path.join(frontendDir, 'node_modules/typescript/lib/typescript.js');

const tsModule = await import(url.pathToFileURL(tsPath).href);
const ts = tsModule.default ?? tsModule;

/** The Settings page and its page modules: where the walk starts. */
function rootFiles() {
  const roots = [path.join(srcDir, 'pages/SettingsPage.tsx')];
  const pagesDir = path.join(srcDir, 'pages/settings');
  if (fs.existsSync(pagesDir)) {
    for (const entry of fs.readdirSync(pagesDir, { recursive: true })) {
      const file = path.join(pagesDir, String(entry));
      if (/\.tsx$/.test(file) && !/\.test\.tsx$/.test(file)) roots.push(file);
    }
  }
  return roots.sort();
}

/** Components whose texts are not settings: shared UI pieces. */
const NOT_FOLLOWED = new Set([
  'Card', 'CardHeader', 'CardContent', 'Button', 'Select', 'Toggle', 'NumberInput', 'Modal', 'ConfirmModal',
  'LoadingBlock', 'CopyButton', 'SecretInput', 'PasswordField', 'SubmitBlockedHint', 'LicencesModal', 'GcodeEditor',
  'SelectSearch', 'Tooltip', 'InfoTooltip', 'ColorSwatch',
]);

const ANCHOR = /^(card|page)-[a-z0-9]+(?:-[a-z0-9]+)*$/;

function keepKey(key) {
  if (!/^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$/.test(key)) return false;
  if (key.startsWith('common.')) return false;
  return !/(^|\.)(toast|toasts|error|errors)(\.|$)/.test(key);
}

const parsed = new Map();
function parse(file) {
  if (!parsed.has(file)) {
    const text = fs.readFileSync(file, 'utf8');
    parsed.set(file, ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX));
  }
  return parsed.get(file);
}

function resolveImport(fromFile, spec) {
  if (!spec.startsWith('.')) return null;
  const base = path.resolve(path.dirname(fromFile), spec);
  for (const candidate of [`${base}.tsx`, `${base}.ts`, path.join(base, 'index.tsx'), path.join(base, 'index.ts'), base]) {
    if (fs.existsSync(candidate) && fs.statSync(candidate).isFile() && /\.tsx?$/.test(candidate)) return candidate;
  }
  return null;
}

/** Local name → file, for the relative imports of a source file. */
function importMap(source) {
  const map = new Map();
  for (const statement of source.statements) {
    if (!ts.isImportDeclaration(statement) || statement.importClause?.isTypeOnly) continue;
    const target = resolveImport(source.fileName, statement.moduleSpecifier.text);
    if (!target || !target.endsWith('.tsx')) continue;
    const clause = statement.importClause;
    if (!clause) continue;
    if (clause.name) map.set(clause.name.text, target);
    if (clause.namedBindings && ts.isNamedImports(clause.namedBindings)) {
      for (const element of clause.namedBindings.elements) {
        if (!element.isTypeOnly) map.set(element.name.text, target);
      }
    }
  }
  return map;
}

function anchorOf(node) {
  const attributes = ts.isJsxElement(node)
    ? node.openingElement.attributes
    : ts.isJsxSelfClosingElement(node)
      ? node.attributes
      : null;
  if (!attributes) return null;
  for (const attribute of attributes.properties) {
    if (!ts.isJsxAttribute(attribute) || attribute.name.getText() !== 'id' || !attribute.initializer) continue;
    let value = null;
    if (ts.isStringLiteral(attribute.initializer)) value = attribute.initializer.text;
    else if (ts.isJsxExpression(attribute.initializer) && attribute.initializer.expression && ts.isStringLiteral(attribute.initializer.expression)) {
      value = attribute.initializer.expression.text;
    }
    if (value && ANCHOR.test(value)) return value;
  }
  return null;
}

function tagName(node) {
  const tag = ts.isJsxElement(node) ? node.openingElement.tagName : ts.isJsxSelfClosingElement(node) ? node.tagName : null;
  return tag && ts.isIdentifier(tag) ? tag.text : null;
}

/** String literals a `t(...)` argument can evaluate to. */
function literalKeys(expression) {
  if (!expression) return [];
  if (ts.isStringLiteral(expression) || ts.isNoSubstitutionTemplateLiteral(expression)) return [expression.text];
  if (ts.isConditionalExpression(expression)) return [...literalKeys(expression.whenTrue), ...literalKeys(expression.whenFalse)];
  if (ts.isParenthesizedExpression(expression)) return literalKeys(expression.expression);
  return [];
}

function isTranslateCall(node) {
  if (!ts.isCallExpression(node)) return false;
  const callee = node.expression;
  if (ts.isIdentifier(callee)) return callee.text === 't';
  return ts.isPropertyAccessExpression(callee) && callee.name.text === 't';
}

const index = new Map(); // anchor → Set<key>
const anchorsFound = new Set();
const followed = new Set();

function add(anchor, key) {
  if (!anchor || !keepKey(key)) return;
  if (!index.has(anchor)) index.set(anchor, new Set());
  index.get(anchor).add(key);
}

/** The section ids a file draws itself (not those of what it renders). */
function ownAnchors(source) {
  const found = [];
  const visit = (node) => {
    const anchor = anchorOf(node);
    if (anchor) found.push(anchor);
    ts.forEachChild(node, visit);
  };
  visit(source);
  return [...new Set(found)];
}

function walkFile(file, inherited, depth) {
  const visitKey = `${file}::${inherited ?? ''}`;
  if (followed.has(visitKey) || depth > 6) return;
  followed.add(visitKey);
  const source = parse(file);
  const imports = importMap(source);
  const own = ownAnchors(source);
  // A component that is one section takes its loose texts (labels built
  // above the JSX, option lists) into that section.
  const fileDefault = depth > 0 && own.length === 1 ? own[0] : inherited;

  const visit = (node, anchor) => {
    const here = anchorOf(node);
    if (here) {
      anchorsFound.add(here);
      anchor = here;
    }
    if (isTranslateCall(node)) {
      for (const key of literalKeys(node.arguments[0])) add(anchor, key);
    }
    // `labelKey: 'settings.x'` in option lists drawn through t(option.labelKey).
    if (ts.isPropertyAssignment(node) && ts.isIdentifier(node.name) && /Key$/.test(node.name.text)) {
      for (const key of literalKeys(node.initializer)) add(anchor, key);
    }
    const tag = tagName(node);
    if (tag && anchor && !NOT_FOLLOWED.has(tag) && imports.has(tag)) {
      walkFile(imports.get(tag), anchor, depth + 1);
    }
    ts.forEachChild(node, (child) => visit(child, anchor));
  };
  visit(source, fileDefault);
}

for (const root of rootFiles()) walkFile(root, null, 0);

const result = {};
for (const anchor of [...index.keys()].sort()) result[anchor] = [...index.get(anchor)].sort();
const output = `${JSON.stringify(result, null, 2)}\n`;

const args = new Set(process.argv.slice(2));
if (args.has('--anchors')) {
  process.stdout.write(`${JSON.stringify([...anchorsFound].sort())}\n`);
} else if (args.has('--check')) {
  const current = fs.existsSync(outFile) ? fs.readFileSync(outFile, 'utf8').replace(/\r\n/g, '\n') : '';
  if (current !== output) {
    process.stderr.write(
      'settingsSearchIndex.generated.json is stale: the Settings page texts changed.\n' +
        'Run `npm run settings:index` in frontend/ and commit the result.\n',
    );
    process.exit(1);
  }
} else {
  fs.writeFileSync(outFile, output);
  process.stdout.write(`wrote ${path.relative(frontendDir, outFile)}: ${Object.keys(result).length} sections\n`);
}
